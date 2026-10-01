import copy
import json
import unittest
from pathlib import Path

from pydantic import ValidationError

from keywords import ficha_estandarizada as fe

SINTETICO = Path(__file__).parent / "evaluacion" / "estandarizacion_sintetico"


def ficha_base() -> dict:
    return json.loads((SINTETICO / "900002" / "esperado.json").read_text(encoding="utf-8"))


class TestEsquema(unittest.TestCase):
    def test_ficha_valida(self):
        fe.validar_ficha(ficha_base())

    def test_campo_fuera_del_catalogo(self):
        f = ficha_base()
        f["elegibilidad"][0]["campo"] = "numero_empleados"
        with self.assertRaises(ValidationError):
            fe.validar_ficha(f)

    def test_regla_sin_cita(self):
        f = ficha_base()
        del f["elegibilidad"][0]["cita"]
        with self.assertRaises(ValidationError):
            fe.validar_ficha(f)
        f["elegibilidad"][0]["cita"] = ""
        with self.assertRaises(ValidationError):
            fe.validar_ficha(f)

    def test_porcentaje_fuera_de_rango(self):
        f = ficha_base()
        f["cuantia"]["porcentaje_maximo"] = 140
        with self.assertRaises(ValidationError):
            fe.validar_ficha(f)

    def test_campo_extra(self):
        f = ficha_base()
        f["estado_apertura"] = "abierta"
        with self.assertRaises(ValidationError):
            fe.validar_ficha(f)

    def test_esquema_estricto(self):
        esquema = fe.esquema_estricto()
        objetos = []

        def recorrer(nodo):
            if isinstance(nodo, dict):
                if nodo.get("type") == "object":
                    objetos.append(nodo)
                for v in nodo.values():
                    recorrer(v)
            elif isinstance(nodo, list):
                for v in nodo:
                    recorrer(v)

        recorrer(esquema)
        self.assertGreater(len(objetos), 10)
        for obj in objetos:
            self.assertIs(obj.get("additionalProperties"), False, obj.get("properties"))
            self.assertEqual(set(obj["required"]), set(obj["properties"]))
        texto = json.dumps(esquema)
        for clave in ('"pattern"', '"format"', '"default"', '"minimum"'):
            self.assertNotIn(clave, texto)


class TestCitas(unittest.TestCase):
    TEXTO = ("Artículo 2. Beneficiarios. Quedan excluídas las grandes empresas y las "
             "entidades del sector público, así como las que no estén al corriente.")

    def test_literal(self):
        self.assertTrue(fe.cita_verificada("las entidades del sector público", self.TEXTO))

    def test_tildes_y_espacios(self):
        self.assertTrue(fe.cita_verificada("quedan  excluidas las grandes empresas.", self.TEXTO))

    def test_noventa_por_ciento(self):
        # 10 palabras, una cambiada: 90 %
        cita = "excluídas las grandes empresas y las entidades del sector privado"
        self.assertTrue(fe.cita_verificada(cita, self.TEXTO))

    def test_inventada(self):
        self.assertFalse(fe.cita_verificada("mínimo 10 trabajadores", self.TEXTO))

    def test_finalizar_con_cita_inventada(self):
        f = fe.validar_ficha(ficha_base())
        f["elegibilidad"][0]["cita"] = "mínimo 10 trabajadores"
        ficha, estado = fe.finalizar_ficha(f, self.TEXTO + " con establecimiento en Aragón", [])
        self.assertFalse(ficha["elegibilidad"][0]["cita_verificada"])
        self.assertTrue(ficha["elegibilidad"][1]["cita_verificada"])
        self.assertIn("Cita no verificada en la regla D1", ficha["alertas_calidad"])
        self.assertEqual(ficha["confianza"]["elegibilidad"], "baja")
        self.assertEqual(estado, "revision")
        self.assertNotIn("cita_verificada", f["elegibilidad"][0])  # no muta la entrada

    def test_estado_ok_y_alertas_del_preprocesado(self):
        f = fe.validar_ficha(ficha_base())
        texto = ("quedan excluidas las grandes empresas en la línea de ferias, "
                 "con establecimiento en Aragón")
        ficha, estado = fe.finalizar_ficha(f, texto, ["Texto seleccionado por tamaño"])
        self.assertEqual(estado, "ok")
        self.assertIn("Texto seleccionado por tamaño", ficha["alertas_calidad"])
        fe.validar_ficha(ficha)  # con cita_verificada sigue validando

    def test_estado_revision_por_confianza_baja(self):
        f = copy.deepcopy(fe.validar_ficha(ficha_base()))
        f["confianza"]["plazos"] = "baja"
        for r in f["elegibilidad"]:
            r["cita_verificada"] = True
        self.assertEqual(fe.calcular_estado(f), "revision")


if __name__ == "__main__":
    unittest.main()
