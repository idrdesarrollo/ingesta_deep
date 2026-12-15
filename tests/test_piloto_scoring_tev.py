import math
import sys
import unittest
from pathlib import Path
from unittest import mock

import requests

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "scripts"))

import piloto_scoring_tev as piloto  # noqa: E402
from keywords import scorer  # noqa: E402

UMBRALES = {"azul": 80, "oportunidad": 65, "revisar": 50}


def respuesta(letra, probs=None):
    """Respuesta de Ollama con `letra` y top_logprobs a partir de {token: prob}."""
    probs = probs or {letra: 1.0}
    return {
        "response": letra,
        "logprobs": [{"token": letra, "top_logprobs": [
            {"token": t, "logprob": math.log(p)} for t, p in probs.items()
        ]}],
    }


def conv(id_=1, **cambios):
    base = {
        "id": id_, "codigo_bdns": f"C{id_}", "descripcion": "Ayudas a pymes para digitalización",
        "bases_reguladoras": "Orden de bases", "tipo_convocatoria": "Concurrencia competitiva - canónica",
        "presupuesto_total": 500000, "instrumentos": ["SUBVENCIÓN"], "beneficiarios": ["PYME"],
        "v1_tramitacion_estandarizada": 3, "v2_volumen": 4, "v3_cuantia": 4, "v4_intermediarios": 3,
        "v5_presupuesto_recurrente": 1, "v6_cultura_gestion": 3, "v7_req_tecnicos": 5,
        "v8_plazo_cobro": 3, "v9_historial": 1, "v9_estado": "pendiente",
        "score_pct": 61.5, "nivel_asignado": "revisar",
        "pesos_snapshot": dict(scorer.PESOS_DEFAULT), "ficha": None,
    }
    base.update(cambios)
    return base


def fila_csv(nivel_regla, nivel_tev, analista, confianza_min="0.9", codigo="X"):
    return {"codigo_bdns": codigo, "nivel_regla": nivel_regla, "nivel_tev": nivel_tev,
            "nivel_analista": analista, "confianza_min": confianza_min}


class TestPrompt(unittest.TestCase):
    def test_estado_primero_y_cinco_opciones(self):
        pregunta, opciones = piloto.CRITERIOS["v7_req_tecnicos"]
        prompt = piloto.construir_prompt("ESTADO", pregunta, opciones)
        self.assertTrue(prompt.startswith("State:\nESTADO"))
        self.assertLess(prompt.index("State:"), prompt.index("Task:"))
        self.assertLess(prompt.index("Task:"), prompt.index("Options:"))
        for letra in "ABCDE":
            self.assertIn(f"\n{letra}. ", prompt)

    def test_todas_las_rubricas_tienen_cinco_opciones(self):
        self.assertEqual(set(piloto.CRITERIOS), {
            "v1_tramitacion_estandarizada", "v4_intermediarios", "v5_presupuesto_recurrente",
            "v6_cultura_gestion", "v7_req_tecnicos", "v8_plazo_cobro"})
        for pregunta, opciones in piloto.CRITERIOS.values():
            self.assertEqual(len(opciones), 5)

    def test_estado_truncado(self):
        estado = piloto.construir_estado(conv(descripcion="x" * 50_000), None)
        self.assertEqual(len(estado), piloto.MAX_CARACTERES_ESTADO)

    def test_ficha_solo_aporta_secciones_previstas(self):
        ficha = {"pago": {"anticipo": True}, "titulo": "NO_DEBE_SALIR", "lineas": [{"x": "NO"}],
                 "normativa": []}
        estado = piloto.construir_estado(conv(), ficha)
        self.assertIn('"pago":{"anticipo":true}', estado)
        self.assertNotIn("NO_DEBE_SALIR", estado)
        self.assertNotIn("lineas", estado)
        self.assertNotIn("normativa", estado)   # vacía: no se envía

    def test_sin_ficha_no_hay_bloque_de_ficha(self):
        self.assertNotIn("Ficha estandarizada", piloto.construir_estado(conv(), None))


class TestRespuesta(unittest.TestCase):
    def test_normaliza_sobre_letras_validas(self):
        probs = piloto.probabilidades(respuesta("B", {"B": 0.6, " C": 0.2, "<think>": 0.2}))
        self.assertAlmostEqual(probs["B"], 0.75)
        self.assertAlmostEqual(probs["C"], 0.25)   # el espacio inicial se ignora
        self.assertNotIn("<think>", probs)

    def test_letras_ausentes_cuentan_cero(self):
        nota, confianza = piloto.interpretar(respuesta("E", {"E": 0.5, "D": 0.5}))
        self.assertEqual((nota, confianza), (5, 0.5))

    def test_letra_a_nota(self):
        self.assertEqual([piloto.interpretar(respuesta(l))[0] for l in "ABCDE"], [1, 2, 3, 4, 5])

    def test_sin_logprobs_confianza_cero(self):
        self.assertEqual(piloto.interpretar({"response": "C"}), (3, 0.0))

    def test_respuesta_invalida(self):
        for texto in ("F", "", "The", "AB"):
            with self.assertRaises(ValueError):
                piloto.interpretar({"response": texto})


class TestPuntuar(unittest.TestCase):
    def test_mismas_notas_que_reglas_mismo_score(self):
        c = conv()
        notas = {k: c[k] for k in piloto.CRITERIOS}
        prompts = []

        def preguntar(prompt):
            prompts.append(prompt)
            clave = list(piloto.CRITERIOS)[len(prompts) - 1]
            return respuesta("ABCDE"[notas[clave] - 1])

        fila = piloto.puntuar(c, UMBRALES, preguntar)
        reglas = scorer._calcular_score({k: c[k] for k in scorer.PESOS_DEFAULT},
                                        c["pesos_snapshot"], UMBRALES)
        self.assertEqual(len(prompts), 6)
        self.assertEqual(fila["score_pct_tev"], reglas["score_pct"])
        self.assertEqual(fila["nivel_tev"], reglas["nivel"])
        self.assertEqual(fila["nivel_analista"], "")

    def test_v2_v3_v9_de_reglas(self):
        c = conv()
        fila = piloto.puntuar(c, UMBRALES, lambda p: respuesta("E"))
        for clave in ("v2_volumen", "v3_cuantia", "v9_historial"):
            self.assertNotIn(f"{clave}_tev", fila)
            self.assertEqual(fila[f"{clave}_regla"], c[clave])
        # V1, V4-V8 a 5 y el resto de reglas: el score tev sube
        self.assertGreater(fila["score_pct_tev"], fila["score_pct_regla"])

    def test_confianza_por_criterio(self):
        fila = piloto.puntuar(conv(), UMBRALES, lambda p: respuesta("B", {"B": 0.9, "C": 0.1}))
        self.assertEqual(fila["v7_req_tecnicos_tev"], 2)
        self.assertEqual(fila["v7_req_tecnicos_confianza"], 0.9)
        self.assertEqual(fila["confianza_min"], 0.9)

    def test_pesos_snapshot_como_texto(self):
        import json
        c = conv(pesos_snapshot=json.dumps(scorer.PESOS_DEFAULT))
        self.assertIn("score_pct_tev", piloto.puntuar(c, UMBRALES, lambda p: respuesta("C")))

    def test_fallo_omite_solo_esa_convocatoria(self):
        llamadas = []

        def preguntar(prompt):
            llamadas.append(prompt)
            if len(llamadas) == 1:
                raise requests.ConnectionError("Ollama caído")
            return respuesta("C")

        with mock.patch("builtins.print"):
            filas = piloto.puntuar_muestra([conv(1), conv(2)], UMBRALES, preguntar)
        self.assertEqual([f["id"] for f in filas], [2])

    def test_respuesta_invalida_omite_convocatoria(self):
        with mock.patch("builtins.print"):
            filas = piloto.puntuar_muestra([conv(1)], UMBRALES, lambda p: {"response": "Z"})
        self.assertEqual(filas, [])


class TestResumen(unittest.TestCase):
    def test_resumen(self):
        filas = [piloto.puntuar(conv(i), UMBRALES, lambda p: respuesta("C", {"C": 0.5, "D": 0.5}))
                 for i in range(3)]
        texto = piloto.resumen(filas, 4)
        self.assertIn("Puntuadas 3 de 4 (0 con ficha estandarizada)", texto)
        self.assertIn("v7_req_tecnicos", texto)
        self.assertIn("Con algún criterio de confianza < 0.6: 3 de 3", texto)


class TestEvaluar(unittest.TestCase):
    def test_aciertos(self):
        filas = []
        for i in range(10):
            regla = "revisar" if i < 4 else "descartar"
            tev = "oportunidad" if i < 7 else "azul"
            filas.append(fila_csv(regla, tev, "revisar" if i < 4 else "oportunidad", codigo=str(i)))
        # analista: 0-3 revisar, 4-9 oportunidad. reglas acierta 0-3 (4); tev acierta 4-6 (3)...
        for f in filas[:4]:
            f["nivel_tev"] = "revisar"   # ...y 0-3 (4): 7 en total
        filas.append(fila_csv("revisar", "revisar", ""))   # sin etiqueta: se ignora
        texto = piloto.evaluar(filas)
        self.assertIn("Etiquetadas: 10", texto)
        self.assertIn("Acierto reglas: 4/10 (40%)", texto)
        self.assertIn("Acierto tev:    7/10 (70%)", texto)

    def test_confianza_alta(self):
        filas = [fila_csv("revisar", "azul", "azul", "0.9"), fila_csv("revisar", "azul", "revisar", "0.3")]
        self.assertIn("Acierto tev con confianza >= 0.6: 1/1 (100%)", piloto.evaluar(filas))

    def test_nivel_invalido(self):
        with self.assertRaises(SystemExit) as ctx:
            piloto.evaluar([fila_csv("revisar", "revisar", "alto", codigo="ABC123")])
        self.assertIn("ABC123", str(ctx.exception))

    def test_sin_etiquetas(self):
        with self.assertRaises(SystemExit) as ctx:
            piloto.evaluar([fila_csv("revisar", "revisar", " ")])
        self.assertIn("nivel_analista", str(ctx.exception))

    def test_csv_ida_y_vuelta(self):
        import csv
        import tempfile
        fila = piloto.puntuar(conv(), UMBRALES, lambda p: respuesta("C"))
        fila["nivel_analista"] = fila["nivel_regla"]
        with tempfile.TemporaryDirectory() as tmp:
            ruta = Path(tmp) / "p.csv"
            piloto.escribir_csv([fila], ruta)
            self.assertTrue(ruta.read_bytes().startswith(b"\xef\xbb\xbf"))
            with open(ruta, newline="", encoding="utf-8-sig") as f:
                leidas = list(csv.DictReader(f, delimiter=";"))
        self.assertIn("Acierto reglas: 1/1 (100%)", piloto.evaluar(leidas))
        self.assertIn("(1 con ficha", piloto.resumen([dict(leidas[0], tiene_ficha="True")], 1))


class TestCLI(unittest.TestCase):
    def test_n_cero_falla_sin_conectar(self):
        with mock.patch.object(piloto, "ejecutar") as ejecutar, \
                mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            piloto.main(["--n", "0"])
        ejecutar.assert_not_called()

    def test_opciones_por_defecto(self):
        with mock.patch.object(piloto, "ejecutar") as ejecutar:
            piloto.main([])
        ejecutar.assert_called_once_with(100, "piloto", "tev1:4b", "http://localhost:11434")


if __name__ == "__main__":
    unittest.main()
