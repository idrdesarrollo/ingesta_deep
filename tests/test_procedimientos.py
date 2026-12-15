"""keywords/procedimientos.py sin red: catálogo, entrada, huella, validación y reintentos."""
import unittest
from datetime import date
from decimal import Decimal
from unittest import mock

import requests

from keywords import llm_estandarizador as llm
from keywords import procedimientos as pr
from keywords import resumen

ESTANDAR = "a9000000-0000-4000-8000-000000000001"
CDTI = "a9000000-0000-4000-8000-000000000003"
CLAVE = "sk-or-secreta-123"


def catalogo(**cambios):
    filas = [
        {"id": CDTI, "nombre": "CDTI H1", "descripcion": "Proyecto CDTI, un hito.",
         "predeterminado": False,
         "fases": [{"nombre": "Preparación", "duracion_dias": 30, "responsable": "consultor"},
                   {"nombre": "Denegada", "duracion_dias": None, "responsable": "organismo"}]},
        {"id": ESTANDAR, "nombre": "Subvención estándar", "descripcion": None,
         "predeterminado": True, "fases": []},
    ]
    filas[0].update(cambios)
    return filas


def meta(**cambios):
    m = dict(descripcion="Resolución del CDTI por la que se convocan ayudas a proyectos de I+D",
             organo="ESTADO > MINISTERIO DE CIENCIA > CENTRO PARA EL DESARROLLO TECNOLÓGICO",
             finalidad="Investigación", presupuesto_total=Decimal("1000000"),
             estado_vigencia="Abierta", fecha_inicio_solicitud=date(2026, 11, 1),
             fecha_fin_solicitud=date(2026, 12, 1), text_inicio=None, text_fin=None,
             abierto_indefinido=False, beneficiarios=["PYME"], sectores=[], regiones=[],
             instrumentos=["PRÉSTAMO"], titulo="Ayudas CDTI a la I+D", resumen="Préstamos a pymes.",
             objetivo=None)
    m.update(cambios)
    return m


def respuesta(probs=None, choice=CDTI, tipo="choice"):
    probs = {CDTI: 0.76, ESTANDAR: 0.24} if probs is None else probs
    return {pr.PREGUNTA: {"type": tipo, "choice": choice, "probabilities": probs,
                          "confidence": 0.71}}


def config():
    return llm.cargar_config({"LLM_PROVEEDOR": "openrouter", "OPENROUTER_API_KEY": CLAVE})


class CriteriosTest(unittest.TestCase):
    def test_texto_de_cada_opcion(self):
        opciones = pr.criterios(catalogo())
        self.assertEqual(list(opciones), [CDTI, ESTANDAR])
        self.assertEqual(opciones[CDTI], "CDTI H1. Proyecto CDTI, un hito. Fases: Preparación "
                                         "(30 días, consultor) → Denegada (organismo).")
        self.assertEqual(opciones[ESTANDAR],
                         "Subvención estándar (procedimiento general por defecto).")

    def test_instrucciones_sin_nombres_de_procedimientos(self):
        for nombre in ("CDTI", "ENISA", "Cheque", "estándar"):
            self.assertNotIn(nombre, pr.INSTRUCCIONES)


class EstadoTest(unittest.TestCase):
    def test_secciones(self):
        s = pr.estado(meta(), [(1, "objeto", "Financiar proyectos de I+D"),
                               (2, "otro", "no entra")])
        self.assertEqual(s["Datos de BDNS"], {k: v for k, v in resumen.datos_bdns(meta()).items()
                                              if k != "Estado"})
        self.assertNotIn("Estado", s["Datos de BDNS"])
        self.assertEqual(s["Resumen de la convocatoria"],
                         {"Título": "Ayudas CDTI a la I+D", "Resumen": "Préstamos a pymes."})
        self.assertEqual(s["Texto de las bases"], {"objeto": ["Financiar proyectos de I+D"]})

    def test_sin_resumen_ni_bases(self):
        s = pr.estado(meta(titulo=None, resumen=None))
        self.assertEqual(list(s), ["Datos de BDNS"])

    def test_plazo_calculado_va_como_texto(self):
        s = pr.estado(meta(fecha_fin_solicitud=date(2026, 12, 2), fecha_fin_origen="calculada",
                           text_fin="15 días hábiles desde la publicación"))
        plazo = s["Datos de BDNS"]["Plazo de solicitud"]
        self.assertIn("15 días hábiles desde la publicación", plazo)
        self.assertNotIn("02/12/2026", plazo)


class HuellaTest(unittest.TestCase):
    def setUp(self):
        self.base = pr.huella(pr.estado(meta()), pr.criterios(catalogo()))

    def test_estable(self):
        self.assertEqual(self.base, pr.huella(pr.estado(meta()), pr.criterios(catalogo())))
        self.assertEqual(len(self.base), 64)

    def test_no_depende_del_orden_de_las_claves(self):
        opciones = pr.criterios(catalogo())
        al_reves = dict(reversed(list(opciones.items())))
        self.assertEqual(self.base, pr.huella(pr.estado(meta()), al_reves))

    def test_cambia_con_lo_que_ve_el_modelo(self):
        casos = {
            "descripción de un procedimiento": (meta(), [], catalogo(descripcion="Otra")),
            "fases de un procedimiento": (meta(), [], catalogo(fases=[])),
            "resumen": (meta(resumen="Otro resumen"), [], catalogo()),
            "fragmento": (meta(), [(9, "objeto", "texto nuevo")], catalogo()),
            "presupuesto": (meta(presupuesto_total=Decimal("5")), [], catalogo()),
        }
        for nombre, (m, fr, cat) in casos.items():
            with self.subTest(nombre):
                self.assertNotEqual(self.base, pr.huella(pr.estado(m, fr), pr.criterios(cat)))

    def test_no_cambia_con_el_estado_de_vigencia(self):
        self.assertEqual(self.base, pr.huella(pr.estado(meta(estado_vigencia="Pendiente")),
                                              pr.criterios(catalogo())))

    def test_cambia_con_la_version(self):
        with mock.patch.object(pr, "VERSION", "otra"):
            self.assertNotEqual(self.base, pr.huella(pr.estado(meta()), pr.criterios(catalogo())))


class ValidarTest(unittest.TestCase):
    IDS = [CDTI, ESTANDAR]

    def test_valida(self):
        self.assertEqual(pr.validar(respuesta(), self.IDS),
                         (CDTI, 0.76, {CDTI: 0.76, ESTANDAR: 0.24}))

    def test_enteros_y_redondeo(self):
        elegido, confianza, probs = pr.validar(respuesta({CDTI: 0, ESTANDAR: 1}, ESTANDAR),
                                               self.IDS)
        self.assertEqual((elegido, confianza), (ESTANDAR, 1.0))
        self.assertIsInstance(probs[CDTI], float)

    def test_tolerancia_de_la_suma(self):
        pr.validar(respuesta({CDTI: 0.5, ESTANDAR: 0.505}), self.IDS)

    def test_no_validas(self):
        casos = {
            "falta un procedimiento": respuesta({CDTI: 1}),
            "sobra un id": respuesta({CDTI: 0.5, ESTANDAR: 0.4, "otro": 0.1}),
            "fuera de rango": respuesta({CDTI: 1.2, ESTANDAR: -0.2}),
            "suma 0,9": respuesta({CDTI: 0.6, ESTANDAR: 0.3}),
            "no numérica": respuesta({CDTI: "0.5", ESTANDAR: 0.5}),
            "booleano": respuesta({CDTI: True, ESTANDAR: 0}),
            "elección ajena": respuesta(choice="otro"),
            "refusal": {pr.PREGUNTA: {"type": "refusal"}},
            "tipo score": respuesta(tipo="score"),
            "sin la pregunta": {"otra": {}},
            "answers no es dict": [],
        }
        for nombre, answers in casos.items():
            with self.subTest(nombre):
                with self.assertRaises(pr.RespuestaNoValida):
                    pr.validar(answers, self.IDS)


class SugerirTest(unittest.TestCase):
    OPCIONES = {CDTI: "CDTI H1.", ESTANDAR: "Subvención estándar."}

    def _sugerir(self, efectos):
        with mock.patch.object(pr.llm, "decision", side_effect=efectos) as decision:
            try:
                return pr.sugerir(config(), {"x": 1}, self.OPCIONES, espera_s=0), decision
            except Exception as e:
                e.decision = decision
                raise

    def test_correcta(self):
        s, decision = self._sugerir([(respuesta(), {"input_tokens": 1066, "cost": 4.4e-05})])
        self.assertEqual(s, pr.Sugerencia(CDTI, 0.76, {CDTI: 0.76, ESTANDAR: 0.24}, 1066, 4.4e-05))
        args = decision.call_args.args
        self.assertEqual(args[1], "typesafe/jev-1.13")
        self.assertEqual(args[3][pr.PREGUNTA]["criteria"], self.OPCIONES)

    def test_reintenta_y_suma_el_consumo(self):
        s, decision = self._sugerir([({"x": {}}, {"input_tokens": 10, "cost": 0.1}),
                                     (respuesta(), {"input_tokens": 20, "cost": 0.2})])
        self.assertEqual(decision.call_count, 2)
        self.assertEqual((s.tokens_entrada, round(s.coste, 6)), (30, 0.3))

    def test_respuesta_no_valida_dos_veces(self):
        with self.assertRaises(pr.RespuestaNoValida):
            self._sugerir([({"x": {}}, {})] * 2)

    def test_503_dos_veces(self):
        with self.assertRaises(pr.ServicioNoDisponible) as ctx:
            self._sugerir([llm.ErrorHTTP(503, "caído")] * 2)
        self.assertEqual(ctx.exception.decision.call_count, 2)

    def test_red(self):
        with self.assertRaises(pr.ServicioNoDisponible):
            self._sugerir([requests.ConnectionError("sin red")] * 2)

    def test_402_para_enseguida(self):
        with self.assertRaises(pr.AccesoDenegado) as ctx:
            self._sugerir([llm.ErrorHTTP(402, "sin crédito")])
        self.assertEqual(ctx.exception.decision.call_count, 1)

    def test_400_es_fallo_de_la_convocatoria(self):
        with self.assertRaises(llm.ErrorHTTP) as ctx:
            self._sugerir([llm.ErrorHTTP(400, "mal")] * 2)
        self.assertNotIsInstance(ctx.exception, (pr.ServicioNoDisponible, pr.AccesoDenegado))


class ConfigTest(unittest.TestCase):
    def test_simulado_no_vale(self):
        with self.assertRaises(llm.ConfigInvalida):
            pr.cargar_config({"LLM_PROVEEDOR": "simulado"})

    def test_openrouter(self):
        c = pr.cargar_config({"LLM_PROVEEDOR": "openrouter", "OPENROUTER_API_KEY": CLAVE})
        self.assertEqual(c.api_key, CLAVE)


if __name__ == "__main__":
    unittest.main()
