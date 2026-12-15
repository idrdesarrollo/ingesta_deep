"""keywords/resumen.py sin red: entrada, normalización y petición simulada."""
import json
import unittest
from datetime import date
from decimal import Decimal
from unittest import mock

import requests

from keywords import llm_estandarizador as llm
from keywords import resumen


def meta(**cambios):
    m = dict(descripcion="Extracto de la Orden de 3 de noviembre por la que se convocan ayudas",
             organo="ARAGÓN > DEPARTAMENTO DE INDUSTRIA", finalidad="Comercio",
             presupuesto_total=Decimal("1500000.00"), estado_vigencia="Abierta",
             fecha_inicio_solicitud=date(2026, 11, 1), fecha_fin_solicitud=date(2026, 12, 1),
             text_inicio=None, text_fin=None, abierto_indefinido=False,
             beneficiarios=["PYME Y PERSONAS FÍSICAS QUE DESARROLLAN ACTIVIDAD ECONÓMICA"],
             sectores=[], regiones=["ES24 - ARAGÓN"], instrumentos=None)
    m.update(cambios)
    return m


class EntradaTest(unittest.TestCase):
    def test_metadatos_no_vacios(self):
        texto = resumen.entrada(meta())
        self.assertIn("- Título oficial: Extracto de la Orden", texto)
        self.assertIn("- Presupuesto total de la convocatoria: 1.500.000 €", texto)
        self.assertIn("- Tipo de beneficiario (categoría genérica de BDNS): PYME", texto)
        self.assertIn("- Plazo de solicitud: desde 01/11/2026 hasta 01/12/2026", texto)
        self.assertIn("- Regiones: ES24 - ARAGÓN", texto)
        self.assertNotIn("Sectores", texto)
        self.assertNotIn("Instrumentos", texto)

    def test_omite_los_nulos(self):
        texto = resumen.entrada(meta(presupuesto_total=None, finalidad=None,
                                     fecha_inicio_solicitud=None, fecha_fin_solicitud=None))
        self.assertNotIn("Presupuesto", texto)
        self.assertNotIn("Finalidad", texto)
        self.assertNotIn("Plazo", texto)

    def test_fecha_calculada_va_como_el_texto_original(self):
        texto = resumen.entrada(meta(
            fecha_inicio_solicitud=date(2026, 11, 12), fecha_inicio_origen="calculada",
            text_inicio="Día siguiente a la publicación",
            fecha_fin_solicitud=date(2026, 12, 2), fecha_fin_origen="calculada",
            text_fin="15 días hábiles desde la publicación"))
        self.assertIn("- Plazo de solicitud: desde Día siguiente a la publicación "
                      "hasta 15 días hábiles desde la publicación", texto)
        self.assertNotIn("02/12/2026", texto)

    def test_fecha_de_bdns_o_escrita_va_como_fecha(self):
        for origen in ("bdns", "texto"):
            with self.subTest(origen=origen):
                texto = resumen.entrada(meta(fecha_fin_origen=origen, text_fin="Hasta el 1 de diciembre"))
                self.assertIn("hasta 01/12/2026", texto)

    def test_origen_desconocido_con_texto_va_como_texto(self):
        texto = resumen.entrada(meta(text_fin="un mes desde la publicación"))
        self.assertIn("hasta un mes desde la publicación", texto)

    def test_plazo_en_texto_y_abierto(self):
        texto = resumen.entrada(meta(fecha_fin_solicitud=None, text_fin="un mes desde la publicación"))
        self.assertIn("hasta un mes desde la publicación", texto)
        self.assertIn("abierto, sin fecha de fin", resumen.entrada(meta(abierto_indefinido=True)))

    def test_articulo_del_toponimo_en_su_sitio(self):
        texto = resumen.entrada(meta(organo="LOCAL > OLLERIA, L' > AYUNTAMIENTO DE OLLERIA, L'"))
        self.assertIn("- Órgano convocante: LOCAL > L'OLLERIA > AYUNTAMIENTO DE L'OLLERIA", texto)
        texto = resumen.entrada(meta(organo="LOCAL > CARBALLIÑO, O > AYUNTAMIENTO DE CARBALLIÑO, O"))
        self.assertIn("LOCAL > O CARBALLIÑO > AYUNTAMIENTO DE O CARBALLIÑO", texto)
        texto = resumen.entrada(meta(organo="ARAGÓN > DEPARTAMENTO DE INDUSTRIA, COMERCIO Y EMPLEO"))
        self.assertIn("DEPARTAMENTO DE INDUSTRIA, COMERCIO Y EMPLEO", texto)

    def test_sin_fragmentos(self):
        self.assertIn("No hay texto de las bases", resumen.entrada(meta()))

    def test_bloques_cortados_y_filtrados(self):
        largo = "palabra " * 1000
        texto = resumen.entrada(meta(), [(1, "objeto", "Objeto:  digitalizar\ncomercios"),
                                         (2, "cuantia", largo), (3, "justificacion", "facturas")])
        self.assertIn("TEXTO DE LAS BASES (objeto)\n[F1] Objeto: digitalizar comercios", texto)
        self.assertNotIn("facturas", texto)
        self.assertNotIn("No hay texto de las bases", texto)
        cuantia = texto.split("TEXTO DE LAS BASES (cuantia)\n[F2] ", 1)[1]
        self.assertEqual(len(cuantia), resumen.MAX_TEXTO_BLOQUE)

    def test_bloques_en_orden_fijo_y_numerados_en_ese_orden(self):
        texto = resumen.entrada(meta(), [(1, "cuantia", "c"), (2, "objeto", "o1"), (3, "objeto", "o2")])
        self.assertLess(texto.index("(objeto)"), texto.index("(cuantia)"))
        self.assertIn("(objeto)\n[F1] o1\n[F2] o2\n\nTEXTO DE LAS BASES (cuantia)\n[F3] c", texto)

    def test_sin_fragmentos_pide_objetivo_de_bdns(self):
        self.assertIn("el objetivo, a partir del título oficial y la finalidad", resumen.entrada(meta()))


class DatosBdnsTest(unittest.TestCase):
    def test_orden_formato_y_sin_vacios(self):
        datos = resumen.datos_bdns(meta(organo="LOCAL > OLLERIA, L' > AYUNTAMIENTO DE OLLERIA, L'"))
        self.assertEqual(list(datos), [
            "Título oficial", "Órgano convocante", "Finalidad",
            "Presupuesto total de la convocatoria", "Estado", "Plazo de solicitud",
            "Tipo de beneficiario (categoría genérica de BDNS)", "Regiones"])
        self.assertEqual(datos["Órgano convocante"],
                         "LOCAL > L'OLLERIA > AYUNTAMIENTO DE L'OLLERIA")
        self.assertEqual(datos["Presupuesto total de la convocatoria"], "1.500.000 €")
        self.assertEqual(datos["Plazo de solicitud"], "desde 01/11/2026 hasta 01/12/2026")

    def test_entrada_lista_los_mismos_datos(self):
        m = meta()
        texto = resumen.entrada(m)
        for etiqueta, valor in resumen.datos_bdns(m).items():
            self.assertIn(f"- {etiqueta}: {valor}", texto)


class SeleccionTest(unittest.TestCase):
    def test_tope_por_bloque_y_sin_numerar_lo_que_no_cabe(self):
        media = "x" * (resumen.MAX_TEXTO_BLOQUE - 100)
        vistos = resumen.seleccion([(1, "objeto", media), (2, "objeto", "y" * 300),
                                    (3, "objeto", "no cabe"), (4, "cuantia", "c"),
                                    (5, "objeto", "  "), (6, "plazos", "p")])
        self.assertEqual([i for i, *_ in vistos], [1, 2, 4])
        self.assertEqual(len(vistos[1][2]), 100)
        self.assertEqual(sum(len(t) for _, b, t in vistos if b == "objeto"), resumen.MAX_TEXTO_BLOQUE)


class NormalizarTest(unittest.TestCase):
    def test_titulo_largo_sin_partir_palabras(self):
        titulo = " ".join(["subvenciones"] * 10)            # 129 caracteres
        t, *_ = resumen.normalizar({"titulo": titulo, "resumen": "Algo."})
        self.assertLessEqual(len(t), resumen.MAX_TITULO)
        self.assertTrue(titulo.startswith(t))
        self.assertTrue(t.endswith("subvenciones"))

    def test_titulo_recortado_no_acaba_en_preposicion(self):
        titulo = ("Subvenciones para certificación de productos y servicios de turismo de "
                  "naturaleza en Andalucía oriental")
        t, *_ = resumen.normalizar({"titulo": titulo, "resumen": "Algo."})
        self.assertEqual(t, "Subvenciones para certificación de productos y servicios de turismo de naturaleza")

    def test_colapsa_espacios_y_quita_comillas(self):
        t, r, *_ = resumen.normalizar({"titulo": ' "Ayudas  al\ncomercio." ', "resumen": " Una.\n\n Dos. "})
        self.assertEqual(t, "Ayudas al comercio")
        self.assertEqual(r, "Una. Dos.")

    def test_vacios(self):
        for salida in ({"titulo": " ", "resumen": "r"}, {"titulo": "t", "resumen": ""}, {}):
            with self.assertRaises(ValueError):
                resumen.normalizar(salida)


class ObjetivoTest(unittest.TestCase):
    IDS = [101, 102, 103]

    def norm(self, objetivo="Impulsar la digitalización del comercio.", citas=(1,), ids=IDS):
        return resumen.normalizar({"titulo": "T", "resumen": "R.", "objetivo": objetivo,
                                   "objetivo_citas": list(citas)}, ids)[2:]

    def test_citas_pasan_a_ids_de_fragmento_sin_repetir(self):
        self.assertEqual(self.norm(citas=(3, 1, 3)),
                         ("Impulsar la digitalización del comercio.", [103, 101], "bases"))

    def test_citas_a_fragmentos_que_no_se_dieron_se_quitan(self):
        self.assertEqual(self.norm(citas=(0, 4, True, "2", 2))[1], [102])

    def test_sin_cita_valida_el_objetivo_es_de_bdns(self):
        for citas in ((), (0, 9), (True,)):
            with self.subTest(citas=citas):
                self.assertEqual(self.norm(citas=citas),
                                 ("Impulsar la digitalización del comercio.", None, "bdns"))

    def test_sin_fragmentos_es_de_bdns_aunque_cite(self):
        self.assertEqual(self.norm(citas=(1,), ids=[])[1:], (None, "bdns"))

    def test_objetivo_vacio_o_ausente(self):
        self.assertEqual(self.norm(objetivo="  "), (None, None, None))
        self.assertEqual(resumen.normalizar({"titulo": "T", "resumen": "R."}, self.IDS)[2:],
                         (None, None, None))

    def test_incompleto(self):
        def r(objetivo, origen):
            return resumen.Resumen("T", "R.", objetivo, None, origen, 0, 0, 0.0)
        frag = [(1, "objeto", "texto")]
        self.assertFalse(resumen.objetivo_incompleto(r("O.", "bases"), frag))
        self.assertFalse(resumen.objetivo_incompleto(r("O.", "bdns"), []))      # sin bases: definitivo
        self.assertFalse(resumen.objetivo_incompleto(r("O.", "bdns"), [(1, "anexo", "x")]))
        self.assertTrue(resumen.objetivo_incompleto(r("O.", "bdns"), frag))     # pudo citar
        self.assertTrue(resumen.objetivo_incompleto(r(None, None), []))

    def test_objetivo_largo_se_corta_en_una_frase(self):
        frase = "Fomentar la innovación en las pymes del sector. "
        objetivo, *_ = self.norm(objetivo=frase * 20)
        self.assertLessEqual(len(objetivo), resumen.MAX_OBJETIVO)
        self.assertTrue(objetivo.endswith("sector."))

    def test_objetivo_largo_sin_frases_se_corta_en_palabra(self):
        objetivo, *_ = self.norm(objetivo="ayudas " * 200)
        self.assertLessEqual(len(objetivo), resumen.MAX_OBJETIVO + 1)
        self.assertTrue(objetivo.endswith("ayudas…"))


CONFIG = llm.Config(proveedor="openrouter", api_key="clave-secreta", base_url="http://x",
                    modelo="m1", max_caracteres=240000)


def respuesta(contenido=None, status=200, uso=None, texto=""):
    r = mock.Mock(status_code=status, text=texto)
    r.json.return_value = {"choices": [{"message": {"content": json.dumps(contenido)}}],
                           "usage": uso or {}}
    return r


BIEN = {"titulo": "T", "resumen": "R.", "objetivo": "O.", "objetivo_citas": [2]}


class LlamadaTest(unittest.TestCase):
    def llamar(self, *respuestas, fragmentos=()):
        with mock.patch.object(llm.requests, "post", side_effect=list(respuestas)) as post:
            try:
                return resumen.resumir_llm(CONFIG, meta(), fragmentos, espera_s=0), post
            except Exception as e:
                e.post = post
                raise

    def test_cuerpo_de_la_peticion_y_resultado(self):
        r, post = self.llamar(respuesta(BIEN, uso={"prompt_tokens": 900, "completion_tokens": 120,
                                                   "cost": 0.0004}),
                              fragmentos=[(7, "cuantia", "c"), (9, "objeto", "o")])
        self.assertEqual(r, resumen.Resumen("T", "R.", "O.", [7], "bases", 900, 120, 0.0004))  # [F2] = cuantía
        url, = post.call_args.args
        cuerpo, cabeceras = post.call_args.kwargs["json"], post.call_args.kwargs["headers"]
        self.assertEqual(url, "http://x/chat/completions")
        self.assertEqual(cuerpo["model"], "m1")
        self.assertEqual(cuerpo["temperature"], 0)
        self.assertNotIn("max_tokens", cuerpo)       # el razonamiento lo agotaría
        esquema = cuerpo["response_format"]["json_schema"]
        self.assertEqual((esquema["strict"], esquema["schema"]), (True, resumen.ESQUEMA_LLM))
        self.assertEqual(cuerpo["messages"][0]["content"], resumen.INSTRUCCIONES)
        self.assertEqual(cabeceras["Authorization"], "Bearer clave-secreta")

    def test_fallo_transitorio_se_reintenta(self):
        r, post = self.llamar(respuesta(status=503), respuesta(BIEN))
        self.assertEqual(r.titulo, "T")
        self.assertEqual(post.call_count, 2)

    def test_servicio_no_disponible(self):
        for fallos in ([respuesta(status=503)] * 2, [respuesta(status=429)] * 2,
                       [requests.ConnectionError("no")] * 2, [requests.Timeout("lento")] * 2):
            with self.subTest(fallos=fallos[0]), self.assertRaises(resumen.ServicioNoDisponible):
                self.llamar(*fallos)

    def test_acceso_denegado_sin_reintentar_y_sin_la_clave(self):
        with self.assertRaises(resumen.AccesoDenegado) as ctx:
            self.llamar(respuesta(status=401, texto="clave clave-secreta no válida"))
        self.assertEqual(ctx.exception.post.call_count, 1)
        self.assertNotIn("clave-secreta", str(ctx.exception))

    def test_peticion_rechazada_es_fallo_de_la_convocatoria(self):
        with self.assertRaises(llm.ErrorHTTP) as ctx:
            self.llamar(respuesta(status=400), respuesta(status=400))
        self.assertNotIsInstance(ctx.exception, (resumen.ServicioNoDisponible, resumen.AccesoDenegado))

    def test_respuesta_vacia_o_no_json_es_fallo_de_la_convocatoria(self):
        malo = respuesta()
        malo.json.return_value = {"choices": [{"message": {"content": "no es json"}}]}
        sin_contenido = respuesta()
        sin_contenido.json.return_value = {"choices": [{"message": {"content": None},
                                                         "finish_reason": "length"}]}
        for fallos in ([respuesta({"titulo": "T", "resumen": ""})] * 2, [malo, malo],
                       [sin_contenido] * 2):
            with self.subTest(), self.assertRaises(ValueError):
                self.llamar(*fallos)

    def test_version(self):
        self.assertEqual(resumen.version("m1"), f"resumen-{resumen.VERSION_PROMPT}-m1")
        self.assertNotEqual(resumen.version("m1"), resumen.version("m2"))


class ConfigTest(unittest.TestCase):
    def test_usa_la_de_la_estandarizacion(self):
        c = resumen.cargar_config({"LLM_PROVEEDOR": "openrouter", "OPENROUTER_API_KEY": "k",
                                   "LLM_MODELO": "proveedor/modelo"})
        self.assertEqual(c.modelo, "proveedor/modelo")

    def test_simulado_no_vale(self):
        with self.assertRaises(llm.ConfigInvalida):
            resumen.cargar_config({"LLM_PROVEEDOR": "simulado"})


if __name__ == "__main__":
    unittest.main()
