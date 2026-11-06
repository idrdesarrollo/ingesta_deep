"""keywords/bloques.py: detector de títulos, reglas por título y clasificación con LLM."""
import unittest
from unittest import mock

import requests

from keywords import bloques

CUERPO = "Texto de las bases reguladoras de la convocatoria. " * 4

class EsTituloTest(unittest.TestCase):
    def test_titulos_en_las_cuatro_lenguas(self):
        for linea in ("Artículo 5. Beneficiarios", "Base 3", "BASE TERCERA. Cuantía",
                      "Article 2. Objecte", "Artigo 4. Beneficiarias", "3. artikulua. Xedea",
                      "I. ERANSKINA", "Primero. Objeto.", "12. OBLIGACIONES DE LOS BENEFICIARIOS",
                      "5. Beneficiarios.", "Disposición adicional primera",
                      "BASE 18a.- Pagament.", "BASE SETZENA. Recursos.", "Artículo 6º BENEFICIARIOS."):
            with self.subTest(linea=linea):
                self.assertTrue(bloques.es_titulo(linea))

    def test_citas_y_elementos_de_lista_no_son_titulos(self):
        for linea in ("artículo 68.2 de la Ley 39/2015, de 1 de octubre, del Procedimiento",
                      "Artículo 5 de la Ley 38/2003, General de Subvenciones.",
                      "apartado 3 de la base sexta",
                      "1. Los solicitantes deberán presentar la solicitud en el plazo de un mes "
                      "desde la publicación del extracto en el diario oficial.",
                      "2. Podrán ser beneficiarias las empresas que,",
                      "Artículo 3 establece que las ayudas se concederán"):
            with self.subTest(linea=linea):
                self.assertFalse(bloques.es_titulo(linea))

    def test_elemento_de_lista_partido_en_dos_lineas(self):
        # El PDF parte «3. Era berean, ezingo dira erakunde onuradun izan …» en dos
        # líneas: la segunda sigue en minúscula, así que la primera no es un título.
        linea = "3. Era berean, ezingo dira erakunde onuradun izan"
        self.assertTrue(bloques.es_titulo(linea))                 # sola, parece un título
        self.assertFalse(bloques.es_titulo(linea, "izaera bereko dirulaguntzen edo laguntzen"))
        self.assertTrue(bloques.es_titulo("5. Beneficiarios.", "Podrán solicitar la ayuda…"))
        self.assertTrue(bloques.es_titulo("5. Beneficiarios.", "a) Las empresas…"))   # lista debajo
        # Con palabra clave o en mayúsculas manda la forma, no la línea siguiente
        self.assertTrue(bloques.es_titulo("Artículo 5. Beneficiarios", "que reúnan…"))
        self.assertTrue(bloques.es_titulo("12. OBLIGACIONES", "los beneficiarios…"))

    def test_titulo_limpio_corta_el_cuerpo_de_la_misma_linea(self):
        linea = "Artículo 2. Objeto. " + CUERPO
        self.assertEqual(bloques.titulo_limpio(linea), "Artículo 2. Objeto.")
        # No toca los espacios de dentro: el título tiene que encontrarse en el texto
        self.assertEqual(bloques.titulo_limpio("  Base\xa03.\xa0Cuantía "), "Base\xa03.\xa0Cuantía")


class BloqueDeTituloTest(unittest.TestCase):
    def test_bloques(self):
        casos = {
            "Artículo 5. Beneficiarios": "beneficiarios",
            "Base 9. Criterios de valoración de las solicitudes": "criterios_valoracion",
            "1. Criterios xerais de valoración das solicitudes.": "criterios_valoracion",
            "Article 12. Termini de resolució": "procedimiento",
            "Artigo 6. Prazo de presentación de solicitudes": "plazos_presentacion",
            "3. artikulua. Diruz lagundu daitezkeen gastuak": "gastos",
            "Artículo 15. Reintegro": "reintegro",
            "19. Protecció de dades": "otro",
            "Base\xa04.-\xa0Criterios\xa0de\xa0valoración": "criterios_valoracion",
            "Artículo 7": None,
            None: None,
        }
        for titulo, bloque in casos.items():
            with self.subTest(titulo=titulo):
                self.assertEqual(bloques.bloque_de_titulo(titulo), bloque)

    def test_catalogo_igual_que_la_migracion_011(self):
        self.assertEqual(set(bloques.BLOQUES), {
            'objeto', 'beneficiarios', 'gastos', 'cuantia', 'criterios_valoracion',
            'procedimiento', 'plazos_presentacion', 'pago', 'justificacion',
            'compatibilidad', 'obligaciones', 'reintegro', 'publicidad', 'otro'})
        self.assertEqual(bloques.ESQUEMA_LLM["properties"]["bloque"]["enum"], list(bloques.BLOQUES))


class BloquePorTituloTest(unittest.TestCase):
    def test_solo_si_el_titulo_esta_dentro_del_fragmento(self):
        texto = "…del anterior. Artículo 5. Beneficiarios Podrán solicitar " + "x " * 60
        self.assertEqual(bloques.bloque_por_titulo("Artículo 5. Beneficiarios", texto),
                         "beneficiarios")
        # Desfase de antes del arreglo: la etiqueta es el título del fragmento siguiente
        self.assertIsNone(bloques.bloque_por_titulo("Artículo 6. Cuantía", texto))

    def test_titulo_al_final_del_fragmento_no_cuenta(self):
        # Fragmento de antes del arreglo: casi todo es de la sección anterior
        texto = "el pago se hará " * 10 + "Artículo 7. Cuantía El importe…"
        self.assertIsNone(bloques.bloque_por_titulo("Artículo 7. Cuantía", texto))
        self.assertEqual(bloques.titulo_vigente("Artículo 7. Cuantía", texto, ["Artículo 6. Pago"]),
                         "Artículo 6. Pago")

    def test_cita_o_elemento_de_lista_no_cuentan(self):
        self.assertIsNone(bloques.bloque_por_titulo(
            "artículo 68.2 de la Ley 39/2015", "según el artículo 68.2 de la Ley 39/2015, …"))
        self.assertIsNone(bloques.bloque_por_titulo(
            "3. Plazo de ejecución del proyecto", "3. Plazo de ejecución del proyecto que se "
            "fije en la resolución…"))
        self.assertIsNone(bloques.bloque_por_titulo(None, "texto"))

    def test_titulo_vigente(self):
        self.assertEqual(bloques.titulo_vigente("Base 3. Cuantía", "Base 3. Cuantía El importe…"),
                         "Base 3. Cuantía")
        # Etiqueta que no está en el texto: el último título real de los anteriores
        self.assertEqual(bloques.titulo_vigente(
            "Base 4. Pago", "…del importe máximo.", ["a) las personas físicas", "Base 3. Cuantía"]),
            "Base 3. Cuantía")
        self.assertIsNone(bloques.titulo_vigente(None, "texto", [None, "artículo 5 de la Ley"]))


def respuesta(contenido, status=200):
    r = mock.Mock(status_code=status)
    r.json.return_value = {"message": {"content": contenido}}
    r.raise_for_status.side_effect = (requests.HTTPError(f"{status}") if status >= 400 else None)
    return r


class ClasificarLlmTest(unittest.TestCase):
    def test_peticion_y_respuesta(self):
        with mock.patch.object(bloques.requests, "post",
                               return_value=respuesta('{"bloque": "pago"}')) as post:
            self.assertEqual(bloques.clasificar_llm("Base 9. Abono", "El abono se hará…"), "pago")
        cuerpo = post.call_args.kwargs["json"]
        self.assertEqual(cuerpo["format"], bloques.ESQUEMA_LLM)
        self.assertEqual(cuerpo["options"], {"temperature": 0, "num_ctx": 2048})
        self.assertFalse(cuerpo["stream"])
        sistema, usuario = cuerpo["messages"]
        self.assertEqual(sistema["content"], bloques.INSTRUCCIONES)    # prefijo fijo
        self.assertIn("Base 9. Abono", usuario["content"])

    def test_texto_recortado_y_sin_titulo(self):
        usuario = bloques.mensajes_llm(None, "x " * 2000)[1]["content"]
        self.assertIn("(sin título)", usuario)
        self.assertLessEqual(len(usuario), bloques.MAX_TEXTO_LLM + 80)

    def test_sin_conexion_es_ollama_no_disponible(self):
        with mock.patch.object(bloques.requests, "post", side_effect=requests.ConnectionError("x")):
            with self.assertRaises(bloques.OllamaNoDisponible):
                bloques.clasificar_llm("t", "x")

    def test_bloque_fuera_del_catalogo_o_http_es_fallo_del_fragmento(self):
        with mock.patch.object(bloques.requests, "post", return_value=respuesta('{"bloque": "x"}')):
            with self.assertRaises(ValueError):
                bloques.clasificar_llm("t", "x")
        with mock.patch.object(bloques.requests, "post", return_value=respuesta("", 500)):
            with self.assertRaises(requests.HTTPError):
                bloques.clasificar_llm("t", "x")

    def test_comprobar_ollama(self):
        tags = mock.Mock()
        tags.json.return_value = {"models": [{"name": "otro:1b"}]}
        with mock.patch.object(bloques.requests, "get", return_value=tags):
            with self.assertRaises(bloques.OllamaNoDisponible):   # falta el modelo
                bloques.comprobar_ollama("qwen3:4b-instruct-2507-q8_0")
            bloques.comprobar_ollama("otro:1b")
        with mock.patch.object(bloques.requests, "get", side_effect=requests.ConnectionError("x")):
            with self.assertRaises(bloques.OllamaNoDisponible):
                bloques.comprobar_ollama()

    def test_version_incluye_prompt_y_modelo(self):
        self.assertEqual(bloques.version_llm("m:1"), f"llm-{bloques.VERSION_PROMPT}-m:1")


if __name__ == "__main__":
    unittest.main()

