import functools
import json
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from keywords import estandarizacion as est
from keywords import llm_estandarizador as llm

RAIZ = Path(__file__).resolve().parent.parent
TEXTO = ("Primero. Beneficiarios. Pymes con un máximo de 50 empleados. Segundo. Cuantía. "
         "Hasta 6.000 euros por beneficiario.")


class Fila(dict):
    """Como psycopg2 DictRow: acceso por posición y por nombre."""

    def __getitem__(self, k):
        return list(self.values())[k] if isinstance(k, int) else super().__getitem__(k)

    def __iter__(self):
        return iter(list(self.values()))


class DBDoble:
    """Doble en memoria con las consultas de keywords/estandarizacion.py."""

    def __init__(self, n=5, tablas=True):
        self.tablas = tablas
        self.sentencias = []
        self.convocatorias = {i: f"90000{i}" for i in range(1, n + 1)}
        self.docs = {i: [{"id": 10 * i, "nombre": "Bases.pdf", "url": f"u{i}"}]
                     for i in self.convocatorias}
        self.chunks = {i: {10 * i: [f"{TEXTO} Convocatoria {i}."]} for i in self.convocatorias}
        self.estandarizacion = {}
        self.niveles = {i: "azul" for i in self.convocatorias}

    def asegurar_conexion(self):
        pass

    def query(self, sql, data=None):
        self.sentencias.append((sql, data))
        if "to_regclass" in sql:
            valor = "x" if self.tablas else None
            return [Fila(a=valor, b=valor)]
        if "INSERT INTO convocatoria_estandarizacion" in sql:
            conv_id = data[0]
            if "'error'" in sql:
                if conv_id in self.estandarizacion:
                    self.estandarizacion[conv_id].update(estado="error", error=data[5])
                else:
                    self.estandarizacion[conv_id] = dict(
                        datos=None, schema_version=data[1], version_prompt=data[2],
                        hash_texto=data[4], estado="error", error=data[5])
            else:
                self.estandarizacion[conv_id] = dict(
                    datos=json.loads(data[1]), schema_version=data[2], version_prompt=data[3],
                    hash_texto=data[5], estado=data[6], error=None)
            return None
        if "FROM convocatoria_estandarizacion" in sql:
            f = self.estandarizacion.get(data[0])
            return [Fila(h=f["hash_texto"], s=f["schema_version"], v=f["version_prompt"],
                         e=f["estado"])] if f else []
        if "WHERE c.estado_vigencia = 'Abierta'" in sql:
            assert "sr.nivel_asignado = ANY(%s)" in sql
            return [Fila(id=i, c=c) for i, c in self.convocatorias.items()
                    if self.niveles[i] in data[0]]
        if "WHERE codigo_bdns = %s" in sql:
            return [Fila(id=i, c=c) for i, c in self.convocatorias.items() if c == data[0]]
        if "FROM documentos WHERE" in sql:
            return [Fila(**d) for d in self.docs[data[0]]]
        if "FROM documento_chunks" in sql:
            return [Fila(d=doc, t=t) for doc, ts in self.chunks[data[0]].items() for t in ts]
        if "LEFT JOIN organos" in sql:
            return [Fila(codigo_bdns=self.convocatorias[data[0]], descripcion="Ayudas a pymes",
                         nivel1="LOCAL", nivel2=None, nivel3="AYUNTAMIENTO",
                         presupuesto_total=None, fecha_inicio_solicitud=date(2026, 10, 1),
                         fecha_fin_solicitud=None, text_inicio=None, text_fin=None,
                         regiones_ids=[], sectores_ids=[], beneficiarios_ids=[7],
                         instrumentos_ids=[], finalidad_id=None, reglamento_id=None)]
        if "FROM catalogo_items WHERE id = ANY" in sql:
            return [Fila(id=7, codigo="3", nombre="PYME")]
        raise AssertionError(f"consulta no prevista: {sql}")

    def escrituras(self):
        return [s for s, _ in self.sentencias
                if re.match(r"\s*(INSERT|UPDATE|DELETE)", s, re.IGNORECASE)]


class TestEjecutar(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.salida = Path(self.tmp.name)
        self.config = llm.cargar_config({"LLM_PROVEEDOR": "simulado"})
        self.llm = functools.partial(llm.estandarizar, self.config)
        llm.reiniciar_llamadas_simuladas()

    def tearDown(self):
        self.tmp.cleanup()

    def ejecutar(self, db, llm_fn=None, niveles=llm.NIVELES_DEFECTO, **opciones):
        opciones = est.validar_opciones({"modo": "pendientes", **opciones})
        return est.ejecutar(db, opciones, llm_fn or self.llm, 240_000, self.salida,
                            niveles=niveles, log=lambda *_: None)

    def test_reejecucion_sin_llamadas(self):
        db = DBDoble()
        r1 = self.ejecutar(db)
        self.assertEqual((r1.procesadas, r1.ok), (5, 5))
        r2 = self.ejecutar(db)
        self.assertEqual((r2.procesadas, r2.saltadas), (0, 5))
        self.assertEqual(llm.llamadas_simuladas(), 5)
        fila = db.estandarizacion[1]
        self.assertEqual(fila["version_prompt"], "estandarizacion_v2")
        self.assertEqual(fila["schema_version"], "2.0")
        self.assertEqual(fila["datos"]["criterios_elegibilidad"][0]["cita_verificada"], True)
        self.assertTrue((self.salida / "resumen.json").exists())

    def test_solo_niveles_azul_y_oportunidad(self):
        db = DBDoble()
        db.niveles.update({2: "oportunidad", 3: "revisar", 4: "descartar"})
        r = self.ejecutar(db)
        self.assertEqual(r.procesadas, 3)
        self.assertEqual(sorted(db.estandarizacion), [1, 2, 5])

    def test_niveles_configurables_incluye_revisar(self):
        db = DBDoble()
        db.niveles.update({2: "oportunidad", 3: "revisar", 4: "descartar"})
        r = self.ejecutar(db, niveles=("azul", "oportunidad", "revisar"))
        self.assertEqual(r.procesadas, 4)
        self.assertEqual(sorted(db.estandarizacion), [1, 2, 3, 5])

    def test_texto_nuevo_vuelve_pendiente(self):
        db = DBDoble()
        self.ejecutar(db)
        db.chunks[2][20].append("Tercero. Plazo de un mes.")
        r = self.ejecutar(db)
        self.assertEqual((r.procesadas, r.saltadas), (1, 4))

    def test_forzar(self):
        db = DBDoble()
        self.ejecutar(db)
        self.assertEqual(self.ejecutar(db, forzar=True).procesadas, 5)

    def test_fallo_en_la_tercera(self):
        db = DBDoble()

        def llm_falla(hechos, texto, seleccionado, fecha):
            if hechos["codigo_bdns"] == "900003":
                return llm.ResultadoLLM(None, "intento 2: no valida", "estandarizacion_v2", "m")
            return self.llm(hechos, texto, seleccionado, fecha)

        r = self.ejecutar(db, llm_falla)
        self.assertEqual((r.ok, r.error), (4, 1))
        self.assertEqual(db.estandarizacion[3]["estado"], "error")
        self.assertIsNone(db.estandarizacion[3]["datos"])
        self.assertEqual(sum(f["estado"] == "ok" for f in db.estandarizacion.values()), 4)
        # El error conserva la ficha anterior y vuelve a ser pendiente
        self.ejecutar(db, forzar=True)
        r = self.ejecutar(db, llm_falla, forzar=True)
        self.assertEqual(db.estandarizacion[3]["estado"], "error")
        self.assertIsNotNone(db.estandarizacion[3]["datos"])

    def test_sin_texto_no_llama_y_no_cuenta_para_el_limite(self):
        db = DBDoble()
        db.chunks[1] = {}                                         # bases sin trocear
        db.docs[2].append({"id": 99, "nombre": "Anexo I Modelo de solicitud.pdf", "url": "s"})
        r = self.ejecutar(db, limite=2)
        self.assertEqual((r.sin_texto, r.procesadas), (1, 2))
        self.assertEqual(llm.llamadas_simuladas(), 2)
        self.assertIn(2, db.estandarizacion)                      # solo faltaba el formulario
        self.assertNotIn(1, db.estandarizacion)

    def test_limite_cuenta_solo_llamadas(self):
        db = DBDoble()
        self.ejecutar(db, limite=2)
        r = self.ejecutar(db, limite=2)
        self.assertEqual((r.saltadas, r.procesadas), (2, 2))
        self.assertEqual(sorted(db.estandarizacion), [1, 2, 3, 4])

    def test_prueba_sin_escribir(self):
        db = DBDoble()
        opciones = est.validar_opciones({"modo": "una", "codigo_bdns": "900001", "prueba": True})
        est.ejecutar(db, opciones, self.llm, 240_000, self.salida, log=lambda *_: None)
        self.assertEqual(db.escrituras(), [])
        entrada = json.loads((self.salida / "900001" / "entrada.json").read_text(encoding="utf-8"))
        self.assertIn("máximo de 50 empleados", entrada["texto"])
        self.assertEqual(entrada["hechos"]["beneficiarios"], [{"codigo": "3", "nombre": "PYME"}])
        ficha = json.loads((self.salida / "900001" / "ficha.json").read_text(encoding="utf-8"))
        self.assertEqual(ficha["codigo_bdns"], "900001")

    def test_consultas_y_escrituras(self):
        db = DBDoble()
        self.ejecutar(db)
        chunks = [s for s, _ in db.sentencias if "FROM documento_chunks" in s]
        self.assertTrue(chunks)
        self.assertTrue(all("WHERE convocatoria_id = %s" in s for s in chunks))
        self.assertTrue(db.escrituras())
        self.assertTrue(all("INTO convocatoria_estandarizacion" in s for s in db.escrituras()))

    def test_fecha_analisis(self):
        db = DBDoble(n=1)
        self.ejecutar(db, fecha_analisis="2026-12-01")
        datos = db.estandarizacion[1]["datos"]
        self.assertEqual(datos["fecha_analisis"], "2026-12-01")
        # El tiempo no vuelve pendiente: otra fecha, mismo texto, sin llamada
        r = self.ejecutar(db, fecha_analisis="2026-12-02")
        self.assertEqual((r.procesadas, r.saltadas), (0, 1))
        self.assertEqual(db.estandarizacion[1]["datos"]["fecha_analisis"], "2026-12-01")
        # --forzar la refresca
        self.ejecutar(db, forzar=True, fecha_analisis="2026-12-02")
        self.assertEqual(db.estandarizacion[1]["datos"]["fecha_analisis"], "2026-12-02")

    def test_fila_v1_vuelve_pendiente(self):
        db = DBDoble(n=1)
        self.ejecutar(db)
        db.estandarizacion[1].update(schema_version="1.0", version_prompt="estandarizacion_v1")
        self.assertEqual(self.ejecutar(db).procesadas, 1)
        self.assertEqual(db.estandarizacion[1]["schema_version"], "2.0")

    def test_entrada_lleva_la_fecha(self):
        db = DBDoble(n=1)
        opciones = est.validar_opciones({"modo": "una", "codigo_bdns": "900001",
                                         "prueba": True, "fecha_analisis": "2026-11-20"})
        est.ejecutar(db, opciones, self.llm, 240_000, self.salida, log=lambda *_: None)
        entrada = json.loads((self.salida / "900001" / "entrada.json").read_text(encoding="utf-8"))
        self.assertEqual(entrada["fecha_analisis"], "2026-11-20")

    def test_falta_tabla(self):
        with self.assertRaises(est.TablaFaltante):
            self.ejecutar(DBDoble(tablas=False))
        self.assertEqual(llm.llamadas_simuladas(), 0)


class TestOpciones(unittest.TestCase):
    def test_defectos(self):
        o = est.validar_opciones({"modo": "pendientes"})
        self.assertEqual((o.limite, o.forzar, o.prueba, o.codigo_bdns), (20, False, False, None))

    def test_codigo_vacio(self):
        for codigo in (None, "", "  "):
            with self.assertRaises(est.OpcionesInvalidas):
                est.validar_opciones({"modo": "una", "codigo_bdns": codigo})

    def test_limite_fuera_de_rango(self):
        for limite in (0, 1001, "20", True):
            with self.assertRaises(est.OpcionesInvalidas):
                est.validar_opciones({"modo": "pendientes", "limite": limite})
        self.assertEqual(est.validar_opciones({"modo": "pendientes", "limite": 1000}).limite, 1000)

    def test_fecha_por_defecto_e_invalida(self):
        self.assertEqual(est.validar_opciones({"modo": "pendientes"}).fecha_analisis, date.today())
        self.assertEqual(est.validar_opciones({"modo": "pendientes",
                                               "fecha_analisis": "2026-10-01"}).fecha_analisis,
                         date(2026, 10, 1))
        for valor in ("01/10/2026", "20261001", "2026-13-01"):
            with self.assertRaises(est.OpcionesInvalidas):
                est.validar_opciones({"modo": "pendientes", "fecha_analisis": valor})

    def test_tarea_fecha_invalida_no_conecta(self):
        import estandarizarConvocatorias as tarea
        with mock.patch("keywords.db.conectar") as conectar,                 mock.patch.dict("os.environ", {"LLM_PROVEEDOR": "simulado"}):
            self.assertEqual(tarea.main(["--pendientes", "--fecha-analisis", "01/10/2026"]), 2)
        conectar.assert_not_called()

    def test_tarea_falla_antes_de_conectar(self):
        import estandarizarConvocatorias as tarea
        with mock.patch("keywords.db.conectar") as conectar, \
                mock.patch.dict("os.environ", {"LLM_PROVEEDOR": "simulado"}):
            self.assertEqual(tarea.main(["--pendientes", "--limite", "0"]), 2)
        conectar.assert_not_called()


class TestIngestaNoImporta(unittest.TestCase):
    def test_tareas_de_ingesta(self):
        nuevos = re.compile(
            r"^\s*(?:from|import)\s.*\b(?:estandarizacion|llm_estandarizador|"
            r"preprocesado_texto|ficha_estandarizada)\b", re.MULTILINE)
        for nombre in ("convocatorias.py", "convRecientes.py", "convocatoriasFecha.py",
                       "updateConvoca.py", "updateInfo.py", "resolverHistorial.py",
                       "keywords/datBBDD.py"):
            codigo = (RAIZ / nombre).read_text(encoding="utf-8")
            self.assertIsNone(nuevos.search(codigo), nombre)


if __name__ == "__main__":
    unittest.main()
