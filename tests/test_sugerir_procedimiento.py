"""sugerirProcedimiento.py sin bases de datos ni Jev: lotes, catálogo y modelo falsos."""
import contextlib
import csv
import io
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import psycopg2

import sugerirProcedimiento as sp
from keywords import llm_estandarizador as llm
from keywords import procedimientos as pr

ESTANDAR = "a9000000-0000-4000-8000-000000000001"
CDTI = "a9000000-0000-4000-8000-000000000003"
CATALOGO = [
    {"id": CDTI, "nombre": "CDTI H1", "descripcion": "Proyecto CDTI, un hito.",
     "predeterminado": False, "fases": []},
    {"id": ESTANDAR, "nombre": "Subvención estándar", "descripcion": "General.",
     "predeterminado": True, "fases": []},
]
OPCIONES = pr.criterios(CATALOGO)
CONFIG = llm.Config(proveedor="openrouter", api_key="k", base_url="http://x", modelo="m",
                    max_caracteres=240000)


def conv(i, estado="Abierta", fragmentos=(), **kw):
    f = dict(id=i, codigo_bdns=str(900000 + i), descripcion=f"Convocatoria {i}",
             organo="ESTADO > MINISTERIO", finalidad=None, presupuesto_total=None,
             estado_vigencia=estado, fecha_inicio_solicitud=None, fecha_fin_solicitud=None,
             fecha_inicio_origen=None, fecha_fin_origen=None, text_inicio=None, text_fin=None,
             abierto_indefinido=False, beneficiarios=[], sectores=[], regiones=[],
             instrumentos=[], titulo=None, resumen=None, objetivo=None, huella_guardada=None,
             fragmentos=list(fragmentos))
    f.update(kw)
    return f


def huella_actual(f):
    return pr.huella(pr.estado(f, f["fragmentos"]), OPCIONES)


class Base:
    """La base de ingesta en memoria: aplica en Python los filtros de WHERE."""

    def __init__(self, filas, topados=(), lote=2):
        self.filas, self.topados, self.n = sorted(filas, key=lambda f: f["id"]), set(topados), lote

    def lote(self, cur, modo, ultimo, args):
        def entra(f):
            if modo == "codigo":
                return f["codigo_bdns"] == args.codigo
            if f["estado_vigencia"] == "Cerrada" or f["id"] in self.topados:
                return False
            return (f["huella_guardada"] is None) == (modo == "nuevas")
        return [dict(f) for f in self.filas if f["id"] > ultimo and entra(f)][: self.n]


class ConnFalsa:
    def __init__(self):
        self.commits, self.rollbacks = 0, 0

    def cursor(self, **kw):
        return mock.MagicMock()

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def sugerencia(_config, state, opciones, elegido=CDTI):
    probs = {i: (0.8 if i == elegido else 0.2 / (len(opciones) - 1)) for i in opciones}
    return pr.Sugerencia(elegido, 0.8, probs, 1000, 0.00004)


def silencio():
    pila = contextlib.ExitStack()
    pila.enter_context(contextlib.redirect_stdout(io.StringIO()))
    pila.enter_context(contextlib.redirect_stderr(io.StringIO()))
    return pila


def args(**kw):
    a = dict(limite=None, codigo=None, lote=2, hilos=2, ensayo=None)
    a.update(kw)
    return SimpleNamespace(**a)


class EjecutarTest(unittest.TestCase):
    def _ejecutar(self, filas, sugerir=sugerencia, topados=(), **kw):
        self.enviadas, self.escritas = [], []
        self.ejecucion = mock.Mock()
        conn = ConnFalsa()

        def sug(config, state, opciones):
            self.enviadas.append(state["Datos de BDNS"]["Título oficial"])
            return sugerir(config, state, opciones)

        def ev(cur, sql, filas_sql, **kw_):
            self.assertIn("ON CONFLICT (convocatoria_id) DO UPDATE", sql)
            self.escritas.extend(filas_sql)

        base = Base(filas, topados)
        with mock.patch.object(sp, "_lote", base.lote), \
                mock.patch.object(sp, "execute_values", side_effect=ev), silencio():
            codigo = sp.ejecutar(conn, None if kw.get("ensayo") else self.ejecucion,
                                 args(**kw), CONFIG, CATALOGO, sugerir=sug)
        self.conn = conn
        return codigo

    def test_sin_sugerencia_se_envia_y_se_guarda(self):
        f = conv(1)
        self.assertEqual(self._ejecutar([f]), 0)
        self.assertEqual(self.enviadas, ["Convocatoria 1"])
        (fila,) = self.escritas
        self.assertEqual(fila[:3], (1, CDTI, 0.8))
        self.assertEqual(json.loads(fila[3])[CDTI], 0.8)
        self.assertEqual(fila[4], huella_actual(f))
        self.assertEqual(fila[5], f"{pr.VERSION}-{pr.MODELO}")
        self.assertEqual(self.conn.commits, 1)

    def test_misma_huella_no_se_envia(self):
        f = conv(1)
        f["huella_guardada"] = huella_actual(f)
        self._ejecutar([f])
        self.assertEqual((self.enviadas, self.escritas), ([], []))

    def test_huella_distinta_se_reenvia(self):
        self._ejecutar([conv(1, huella_guardada="vieja")])
        self.assertEqual(self.enviadas, ["Convocatoria 1"])
        self.assertEqual(len(self.escritas), 1)

    def test_cerrada_solo_con_codigo(self):
        cerrada = conv(1, estado="Cerrada", huella_guardada="vieja")
        self._ejecutar([cerrada, conv(2, estado="Cerrada")])
        self.assertEqual(self.enviadas, [])
        f = conv(1, estado="Cerrada")
        f["huella_guardada"] = huella_actual(f)
        self._ejecutar([f, conv(2)], codigo="900001")
        self.assertEqual(self.enviadas, ["Convocatoria 1"])

    def test_tope_de_errores(self):
        self._ejecutar([conv(1), conv(2)], topados={1})
        self.assertEqual(self.enviadas, ["Convocatoria 2"])

    def test_limite_cuenta_primero_las_nuevas(self):
        filas = [conv(1, huella_guardada="vieja"), conv(2), conv(3), conv(4, huella_guardada="x")]
        self._ejecutar(filas, limite=3)
        self.assertEqual(self.enviadas, ["Convocatoria 2", "Convocatoria 3", "Convocatoria 1"])

    def test_servicio_caido_codigo_0_sin_errores(self):
        def caido(*a):
            raise pr.ServicioNoDisponible("HTTP 503")
        self.assertEqual(self._ejecutar([conv(1), conv(2), conv(3)], sugerir=caido), 0)
        self.ejecucion.registrar.assert_not_called()
        self.assertEqual(len(self.enviadas), 2)        # para tras el primer lote

    def test_clave_rechazada_codigo_1(self):
        def denegado(*a):
            raise pr.AccesoDenegado("HTTP 402")
        self.assertEqual(self._ejecutar([conv(1)], sugerir=denegado), 1)
        self.ejecucion.registrar.assert_not_called()

    def test_respuesta_no_valida_registra_y_no_escribe(self):
        def mala(_c, state, _o):
            if state["Datos de BDNS"]["Título oficial"] == "Convocatoria 1":
                raise pr.RespuestaNoValida("suman 0.9")
            return sugerencia(_c, state, _o)
        self.assertEqual(self._ejecutar([conv(1), conv(2)], sugerir=mala), 0)
        self.assertEqual([fila[0] for fila in self.escritas], [2])
        etapa, error = self.ejecucion.registrar.call_args.args
        self.assertEqual(etapa, "procedimiento")
        self.assertIsInstance(error, pr.RespuestaNoValida)
        kw = self.ejecucion.registrar.call_args.kwargs
        self.assertEqual((kw["codigo_bdns"], kw["convocatoria_id"]), ("900001", 1))
        self.assertEqual(kw["contexto"]["modelo"], pr.MODELO)

    def test_ensayo_escribe_csv_y_no_la_base(self):
        with tempfile.TemporaryDirectory() as d:
            ruta = os.path.join(d, "s.csv")
            self._ejecutar([conv(1)], ensayo=ruta)
            with open(ruta, encoding="utf-8", newline="") as fh:
                filas = list(csv.DictReader(fh))
        self.assertEqual(self.escritas, [])
        self.assertEqual(self.conn.commits, 0)
        self.assertEqual(filas[0]["procedimiento"], "CDTI H1")
        self.assertEqual(filas[0]["CDTI H1"], "0.8")
        self.assertEqual(filas[0]["Subvención estándar"], "0.2")


class SqlTest(unittest.TestCase):
    def test_filtros(self):
        self.assertIn("c.estado_vigencia <> 'Cerrada'", sp.WHERE["nuevas"])
        self.assertIn("p.convocatoria_id IS NULL", sp.WHERE["nuevas"])
        self.assertIn("p.convocatoria_id IS NOT NULL", sp.WHERE["cambios"])
        for modo in ("nuevas", "cambios"):
            self.assertIn("e.etapa = 'procedimiento'", sp.WHERE[modo])
            self.assertIn("HAVING count(*) >= %(max_intentos)s", sp.WHERE[modo])
        self.assertNotIn("Cerrada", sp.WHERE["codigo"])
        self.assertNotIn("max_intentos", sp.WHERE["codigo"])


class CatalogoTest(unittest.TestCase):
    def _db(self, filas):
        db = mock.Mock()
        db.query.return_value = filas
        return lambda: db

    def test_lee_y_cierra(self):
        db = mock.Mock()
        db.query.return_value = CATALOGO
        self.assertEqual(sp.leer_catalogo(lambda: db), CATALOGO)
        db.query.assert_called_once_with(pr.SQL_CATALOGO)
        db.close.assert_called_once()

    def test_menos_de_dos(self):
        with self.assertRaises(sp.CatalogoNoDisponible):
            sp.leer_catalogo(self._db(CATALOGO[:1]))

    def test_sin_conexion(self):
        def falla():
            raise psycopg2.OperationalError("could not connect")
        with self.assertRaises(sp.CatalogoNoDisponible):
            sp.leer_catalogo(falla)


class MainTest(unittest.TestCase):
    def _main(self, leer, config=None):
        with mock.patch.object(sp, "conectar_transaccional") as conectar, \
                mock.patch.object(pr, "cargar_config",
                                  side_effect=config or (lambda: CONFIG)), silencio():
            codigo = sp.main([], leer=leer)
        return codigo, conectar

    def test_configuracion_no_valida_codigo_2(self):
        codigo, conectar = self._main(lambda: CATALOGO, config=llm.ConfigInvalida("x"))
        self.assertEqual(codigo, 2)
        conectar.assert_not_called()

    def test_falta_plataforma_codigo_2(self):
        def leer():
            raise ValueError("PLATAFORMA_DB_NAME es obligatoria")
        self.assertEqual(self._main(leer)[0], 2)

    def test_catalogo_no_disponible_codigo_0_sin_ingesta(self):
        def leer():
            raise sp.CatalogoNoDisponible("no responde")
        codigo, conectar = self._main(leer)
        self.assertEqual(codigo, 0)
        conectar.assert_not_called()

    def test_permisos_en_la_plataforma_codigo_1(self):
        def leer():
            raise psycopg2.errors.InsufficientPrivilege("permission denied")
        self.assertEqual(self._main(leer)[0], 1)


if __name__ == "__main__":
    unittest.main()
