"""keywords/resumen.py sin Ollama: entrada, normalización y petición simulada."""
import json
import unittest
from datetime import date
from decimal import Decimal
from unittest import mock

import requests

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
        largo = "palabra " * 500
        texto = resumen.entrada(meta(), [("objeto", "Objeto:  digitalizar\ncomercios"),
                                         ("cuantia", largo), ("justificacion", "facturas")])
        self.assertIn("TEXTO DE LAS BASES (objeto)\nObjeto: digitalizar comercios", texto)
        self.assertNotIn("facturas", texto)
        self.assertNotIn("No hay texto de las bases", texto)
        cuantia = texto.split("TEXTO DE LAS BASES (cuantia)\n", 1)[1]
        self.assertEqual(len(cuantia), resumen.MAX_TEXTO_BLOQUE)

    def test_bloques_en_orden_fijo(self):
        texto = resumen.entrada(meta(), [("cuantia", "c"), ("objeto", "o")])
        self.assertLess(texto.index("(objeto)"), texto.index("(cuantia)"))


class NormalizarTest(unittest.TestCase):
    def test_titulo_largo_sin_partir_palabras(self):
        titulo = " ".join(["subvenciones"] * 10)            # 129 caracteres
        t, _ = resumen.normalizar({"titulo": titulo, "resumen": "Algo."})
        self.assertLessEqual(len(t), resumen.MAX_TITULO)
        self.assertTrue(titulo.startswith(t))
        self.assertTrue(t.endswith("subvenciones"))

    def test_titulo_recortado_no_acaba_en_preposicion(self):
        titulo = ("Subvenciones para certificación de productos y servicios de turismo de "
                  "naturaleza en Andalucía oriental")
        t, _ = resumen.normalizar({"titulo": titulo, "resumen": "Algo."})
        self.assertEqual(t, "Subvenciones para certificación de productos y servicios de turismo de naturaleza")

    def test_colapsa_espacios_y_quita_comillas(self):
        t, r = resumen.normalizar({"titulo": ' "Ayudas  al\ncomercio." ', "resumen": " Una.\n\n Dos. "})
        self.assertEqual(t, "Ayudas al comercio")
        self.assertEqual(r, "Una. Dos.")

    def test_vacios(self):
        for salida in ({"titulo": " ", "resumen": "r"}, {"titulo": "t", "resumen": ""}, {}):
            with self.assertRaises(ValueError):
                resumen.normalizar(salida)


class LlamadaTest(unittest.TestCase):
    def _respuesta(self, contenido):
        r = mock.Mock()
        r.json.return_value = {"message": {"content": json.dumps(contenido)}}
        return r

    def test_cuerpo_de_la_peticion(self):
        with mock.patch.object(resumen.requests, "post",
                               return_value=self._respuesta({"titulo": "T", "resumen": "R."})) as post:
            self.assertEqual(resumen.resumir_llm(meta(), [("objeto", "o")], url="http://x"), ("T", "R."))
        url, = post.call_args.args
        cuerpo = post.call_args.kwargs["json"]
        self.assertEqual(url, "http://x/api/chat")
        self.assertEqual(cuerpo["format"], resumen.ESQUEMA_LLM)
        self.assertIs(cuerpo["think"], False)
        self.assertEqual(cuerpo["options"]["temperature"], 0)
        self.assertEqual(cuerpo["messages"][0]["content"], resumen.INSTRUCCIONES)

    def test_sin_conexion(self):
        with mock.patch.object(resumen.requests, "post", side_effect=requests.ConnectionError("no")):
            with self.assertRaises(resumen.OllamaNoDisponible):
                resumen.resumir_llm(meta())

    def test_respuesta_vacia_es_fallo_de_la_convocatoria(self):
        with mock.patch.object(resumen.requests, "post",
                               return_value=self._respuesta({"titulo": "T", "resumen": ""})):
            with self.assertRaises(ValueError):
                resumen.resumir_llm(meta())

    def test_version(self):
        self.assertEqual(resumen.version("m1"), f"resumen-{resumen.VERSION_PROMPT}-m1")
        self.assertNotEqual(resumen.version("m1"), resumen.version("m2"))

    def test_comprobar_usa_el_modelo_del_resumen(self):
        with mock.patch.object(resumen, "comprobar_ollama") as comp:
            resumen.comprobar()
        self.assertEqual(comp.call_args.kwargs["modelo"], resumen.MODELO_LLM)


if __name__ == "__main__":
    unittest.main()
