import json
import unittest
from datetime import date

from pydantic import ValidationError

from keywords import ficha_estandarizada as fe

FECHA = date(2026, 10, 1)


def regla(id_, campo, operador, valor, cita, **extra):
    return {"id": id_, "campo": campo, "operador": operador, "valor": valor,
            "valor_por_miembros": [], "obligatorio": True, "aplica_si": None,
            "excepcion": None, "fecha_referencia": None, "nota": None, "cita": cita,
            **extra}


def ficha_base() -> dict:
    f = fe.ficha_vacia("900002", "Programa de internacionalización", "Agencia", FECHA,
                       confianza="alta")
    f["criterios_elegibilidad"] = [
        regla("D1", "tamano_empresa", "not_in", ["gran_empresa"],
              "quedan excluidas las grandes empresas en la línea de ferias"),
        regla("T1", "ccaa", "==", "02", "con establecimiento en Aragón"),
    ]
    return f


class TestEsquema(unittest.TestCase):
    def assertNoValida(self, f):
        with self.assertRaises(ValidationError):
            fe.validar_ficha(f)

    def test_ficha_valida(self):
        f = fe.validar_ficha(ficha_base())
        self.assertEqual(f["schema_version"], "2.0")
        self.assertEqual(f["fecha_analisis"], "2026-10-01")

    def test_campo_fuera_del_catalogo(self):
        f = ficha_base()
        f["criterios_elegibilidad"][0]["campo"] = "numero_empleados"
        self.assertNoValida(f)

    def test_regla_sin_cita(self):
        f = ficha_base()
        del f["criterios_elegibilidad"][0]["cita"]
        self.assertNoValida(f)
        f["criterios_elegibilidad"][0]["cita"] = ""
        self.assertNoValida(f)

    def test_porcentaje_fuera_de_rango(self):
        f = ficha_base()
        f["cuantia"]["porcentaje_maximo"] = 140
        self.assertNoValida(f)

    def test_cnae_seccion_o_numerico(self):
        f = ficha_base()
        f["sectores_cnae"]["incluidos"] = ["A", "C", "U", "V", "10", "10.1", "62.01"]
        f["sectores_cnae"]["excluidos"] = ["K"]
        fe.validar_ficha(f)
        for malo in ("C10", "W", "c", "AB", "1"):
            f["sectores_cnae"]["incluidos"] = [malo]
            self.assertNoValida(f)

    def test_regla_de_plazo_en_campo_de_fecha(self):
        f = ficha_base()
        f["plazos"]["resolucion_max"] = "3 meses desde el día siguiente al fin del plazo"
        self.assertNoValida(f)
        f["plazos"]["resolucion_max"] = None
        f["plazos"]["resolucion_max_regla"] = "3 meses desde el día siguiente al fin del plazo"
        fe.validar_ficha(f)

    def test_fechas_descritas_en_esquema_estricto(self):
        plazos = fe.esquema_estricto()["$defs"]["Plazos"]["properties"]
        for campo in ("solicitud_inicio", "solicitud_fin", "resolucion_max",
                      "ejecucion_fin", "justificacion_fin"):
            descripcion = plazos[campo]["anyOf"][0].get("description", "")
            self.assertIn("AAAA-MM-DD", descripcion, campo)
            self.assertIn("_regla", descripcion, campo)

    def test_bloque_recursos_ausente(self):
        f = ficha_base()
        del f["recursos"]
        self.assertNoValida(f)

    def test_canal_con_sufijo(self):
        f = ficha_base()
        f["presentacion"]["canal"] = ["registro_general_xyz"]
        self.assertNoValida(f)
        f["presentacion"]["canal"] = ["registro_general"]
        f["presentacion"]["lugares"] = ["Registro General del Ayuntamiento"]
        fe.validar_ficha(f)

    def test_prefijos(self):
        f = ficha_base()
        f["criterios_elegibilidad"][0]["id"] = "X1"
        self.assertNoValida(f)
        for prefijo in "EARPTSDF":
            f["criterios_elegibilidad"][0]["id"] = f"{prefijo}1"
            fe.validar_ficha(f)

    def test_renta_por_miembros(self):
        f = ficha_base()
        f["criterios_elegibilidad"].append(regla(
            "R1", "renta_familiar", "<=", None, "renta máxima de 20.000 euros",
            valor_por_miembros=[{"miembros": 1, "valor": 20000}, {"miembros": 2, "valor": 30000}]))
        r = fe.validar_ficha(f)["criterios_elegibilidad"][2]
        self.assertEqual(len(r["valor_por_miembros"]), 2)

    def test_campo_extra(self):
        f = ficha_base()
        f["convocatorias"] = []
        self.assertNoValida(f)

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
        self.assertGreater(len(objetos), 25)
        for obj in objetos:
            self.assertIs(obj.get("additionalProperties"), False, obj.get("properties"))
            self.assertEqual(set(obj["required"]), set(obj["properties"]))
        texto = json.dumps(esquema)
        for clave in ('"pattern"', '"format"', '"default"', '"minimum"', '"const"'):
            self.assertNotIn(clave, texto)
        self.assertEqual(esquema["properties"]["schema_version"]["enum"], ["2.0"])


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
        f["criterios_elegibilidad"][0]["cita"] = "mínimo 10 trabajadores"
        ficha, estado = fe.finalizar_ficha(f, self.TEXTO + " con establecimiento en Aragón", [])
        self.assertFalse(ficha["criterios_elegibilidad"][0]["cita_verificada"])
        self.assertTrue(ficha["criterios_elegibilidad"][1]["cita_verificada"])
        self.assertIn("Cita no verificada en la regla D1", ficha["alertas_calidad"])
        self.assertEqual(ficha["confianza"]["criterios_elegibilidad"], "baja")
        self.assertEqual(estado, "revision")
        self.assertNotIn("cita_verificada", f["criterios_elegibilidad"][0])  # no muta la entrada

    def test_estado_ok_y_alertas_del_preprocesado(self):
        f = fe.validar_ficha(ficha_base())
        texto = ("quedan excluidas las grandes empresas en la línea de ferias, "
                 "con establecimiento en Aragón")
        ficha, estado = fe.finalizar_ficha(f, texto, ["Texto seleccionado por tamaño"])
        self.assertEqual(estado, "ok")
        self.assertIn("Texto seleccionado por tamaño", ficha["alertas_calidad"])
        fe.validar_ficha(ficha)  # con cita_verificada sigue validando

    def test_confianza_baja_en_bloque_no_clave_es_ok(self):
        f = fe.validar_ficha(ficha_base())
        for bloque in ("sectores_cnae", "compatibilidad", "cuantia", "presupuesto",
                       "procedimiento_concesion", "tramitacion"):
            f["confianza"][bloque] = "baja"
        for r in f["criterios_elegibilidad"]:
            r["cita_verificada"] = True
        self.assertEqual(fe.calcular_estado(f), "ok")

    def test_confianza_baja_en_bloque_clave_es_revision(self):
        for bloque in fe.BLOQUES_CLAVE:
            f = fe.validar_ficha(ficha_base())
            for r in f["criterios_elegibilidad"]:
                r["cita_verificada"] = True
            f["confianza"][bloque] = "baja"
            self.assertEqual(fe.calcular_estado(f), "revision", bloque)

    def test_fecha_analisis_la_fija_el_codigo(self):
        f = fe.validar_ficha(ficha_base())
        f["fecha_analisis"] = "2020-01-01"  # lo que hubiera devuelto el LLM
        ficha, _ = fe.finalizar_ficha(f, "", [], date(2026, 12, 1))
        self.assertEqual(ficha["fecha_analisis"], "2026-12-01")


if __name__ == "__main__":
    unittest.main()
