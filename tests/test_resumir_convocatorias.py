"""resumirConvocatorias.py sin base de datos ni LLM: selector, conexión y LLM falsos."""
import contextlib
import csv
import io
import os
import tempfile
import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

import resumirConvocatorias as rc
from keywords import llm_estandarizador as llm
from keywords import resumen

CONFIG = llm.Config(proveedor="openrouter", api_key="k", base_url="http://x", modelo="m1",
                    max_caracteres=240000)


def conv(i, fragmentos=(), **kw):
    f = dict(id=i, codigo_bdns=str(900000 + i), descripcion=f"Extracto {i}",
             estado_vigencia="Abierta", fragmentos=list(fragmentos))
    f.update(kw)
    return f


def res(titulo="T", texto="R.", objetivo="O.", fuentes=None, tokens=(0, 0), coste=0.0,
        origen=None):
    if origen is None:
        origen = None if objetivo is None else ("bases" if fuentes else "bdns")
    return resumen.Resumen(titulo, texto, objetivo, fuentes, origen, *tokens, coste)


class SelectorFalso:
    def __init__(self, filas, lote=2):
        self.filas, self.n = sorted(filas, key=lambda f: f["id"]), lote

    def total(self):
        return len(self.filas)

    def lote(self, ultimo):
        return [f for f in self.filas if f["id"] > ultimo][: self.n]


class ConnFalsa:
    def __init__(self, rowcount=0):
        self.commits, self.rollbacks, self.cur = 0, 0, mock.MagicMock()
        self.cur.__enter__.return_value.rowcount = rowcount

    def cursor(self):
        return self.cur

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def escritas(*ids):
    """side_effect de execute_values: el UPDATE (fetch=True) devuelve esos ids."""
    def ev(cur, sql, filas, **kw):
        return [(i,) for i in ids] if kw.get("fetch") else None
    return ev


def silencio():
    pila = contextlib.ExitStack()
    pila.enter_context(contextlib.redirect_stdout(io.StringIO()))
    pila.enter_context(contextlib.redirect_stderr(io.StringIO()))
    return pila


class ArgumentosTest(unittest.TestCase):
    def test_desde_obligatoria_antes_de_conectar(self):
        with mock.patch.object(rc, "conectar_transaccional") as conectar, silencio():
            with self.assertRaises(SystemExit):
                rc.main([])
        conectar.assert_not_called()

    def test_configuracion_no_valida_codigo_2_sin_conectar(self):
        with mock.patch.object(rc, "conectar_transaccional") as conectar, \
                mock.patch.object(resumen, "cargar_config", side_effect=llm.ConfigInvalida("x")), \
                silencio():
            self.assertEqual(rc.main(["--desde", "2026-11-11"]), 2)
        conectar.assert_not_called()

    def test_fecha_no_valida(self):
        with silencio(), self.assertRaises(SystemExit):
            rc.argumentos(["--desde", "11/11/2026"])

    def test_valores(self):
        a = rc.argumentos(["--desde", "2026-11-11", "--limite", "5"])
        self.assertEqual((a.desde, a.limite, a.lote, a.ensayo), (date(2026, 11, 11), 5, rc.LOTE, None))


class LlmTest(unittest.TestCase):
    def test_pasa_metadatos_y_fragmentos(self):
        vistos = []

        def resumir(meta, fragmentos):
            vistos.append((meta["codigo_bdns"], fragmentos))
            return res("Título", "Resumen.", "Objetivo.", [10])
        salida, fallos, caido = rc.por_llm([conv(1, [(10, "objeto", "o")])], resumir, hilos=2)
        self.assertEqual(vistos, [("900001", [(10, "objeto", "o")])])
        self.assertEqual([(f["id"], r.titulo, r.objetivo_fuentes) for f, r in salida],
                         [(1, "Título", [10])])
        self.assertEqual((fallos, caido), ([], None))

    def test_fallo_de_una_convocatoria_y_servicio_caido(self):
        def resumir(meta, fragmentos):
            if meta["id"] == 2:
                raise ValueError("resumen vacío")
            if meta["id"] == 3:
                raise resumen.ServicioNoDisponible("HTTP 503")
            return res()
        salida, fallos, caido = rc.por_llm([conv(1), conv(2), conv(3)], resumir)
        self.assertEqual([f["id"] for f, _ in salida], [1])
        self.assertEqual([f["id"] for f, _ in fallos], [2])
        self.assertIsInstance(caido, resumen.ServicioNoDisponible)

    def test_acceso_denegado_manda_sobre_servicio_caido(self):
        def resumir(meta, fragmentos):
            raise (resumen.AccesoDenegado("401") if meta["id"] == 2
                   else resumen.ServicioNoDisponible("503"))
        _, fallos, caido = rc.por_llm([conv(1), conv(2), conv(3)], resumir, hilos=1)
        self.assertEqual(fallos, [])
        self.assertIsInstance(caido, resumen.AccesoDenegado)


class SalidaTest(unittest.TestCase):
    def test_base_un_update_y_commit_por_lote_y_errores_con_etapa_resumen(self):
        conn, ejecucion = ConnFalsa(), mock.Mock()
        salida = rc.Salida(conn, ejecucion, "m1")
        with mock.patch.object(rc, "execute_values", side_effect=escritas(1, 2)) as ev:
            salida.guardar([(conv(1, [(11, "objeto", "o")], huella="h1"),
                             res("T1", "R1.", "O1.", [11, 12], (100, 20), 0.001)),
                            (conv(2, huella="h2"), res("T2", "R2.", "O2.", tokens=(50, 10), coste=0.0005))],
                           [(conv(3), ValueError("vacío"))])
        actualizar, fuentes = ev.call_args_list
        sql = actualizar.args[1]
        self.assertIn("UPDATE convocatorias", sql)
        self.assertIn("c.titulo IS NULL", sql)                      # nunca sobrescribe
        self.assertIn("resumen_huella = v.huella", sql)
        self.assertNotIn("objetivo_fuentes", sql)                   # ya no es una columna (017)
        self.assertTrue(actualizar.kwargs["fetch"])
        v = resumen.version("m1")
        self.assertEqual(actualizar.args[2], [(1, "T1", "R1.", v, "O1.", "bases", "h1"),
                                              (2, "T2", "R2.", v, "O2.", "bdns", "h2")])
        # Fuentes: se borran las de las escritas y se insertan en el orden de la cita.
        cur = conn.cur.__enter__.return_value
        cur.execute.assert_called_once_with(rc.SQL_BORRAR_FUENTES, ([1, 2],))
        self.assertIn("INSERT INTO objetivo_fuentes", fuentes.args[1])
        self.assertIn("JOIN documento_chunks dc", fuentes.args[1])  # salta fragmentos borrados
        self.assertEqual(fuentes.args[2], [(1, 11, 1), (1, 12, 2)])
        self.assertEqual((conn.commits, conn.rollbacks), (1, 0))
        self.assertEqual((salida.guardadas, salida.con_objetivo, salida.de_bases), (2, 2, 1))
        self.assertEqual((salida.incompletos, salida.vistas), (0, 3))   # el 2 no tiene bases
        self.assertEqual((salida.tokens_entrada, salida.tokens_salida), (150, 30))
        self.assertAlmostEqual(salida.coste, 0.0015)
        args, kwargs = ejecucion.registrar.call_args
        self.assertEqual(args[0], "resumen")
        self.assertEqual((kwargs["convocatoria_id"], kwargs["codigo_bdns"]), (3, "900003"))
        self.assertEqual(kwargs["contexto"], {"modelo": "m1", "version": v, "pasada": "nuevas"})

    def test_fuentes_solo_de_las_escritas(self):
        conn = ConnFalsa()
        salida = rc.Salida(conn, mock.Mock(), "m1")
        with mock.patch.object(rc, "execute_values", side_effect=escritas(2)) as ev:
            salida.guardar([(conv(1), res(fuentes=[11])), (conv(2), res(fuentes=[21]))], [])
        _, fuentes = ev.call_args_list
        self.assertEqual(fuentes.args[2], [(2, 21, 1)])
        conn.cur.__enter__.return_value.execute.assert_called_once_with(rc.SQL_BORRAR_FUENTES, ([2],))
        self.assertEqual(salida.guardadas, 1)

    def test_ninguna_escrita_no_toca_las_fuentes(self):
        conn = ConnFalsa()
        with mock.patch.object(rc, "execute_values", side_effect=escritas()) as ev:
            rc.Salida(conn, mock.Mock(), "m1").guardar([(conv(1), res(fuentes=[11]))], [])
        self.assertEqual(ev.call_count, 1)
        conn.cur.__enter__.return_value.execute.assert_not_called()
        self.assertEqual(conn.commits, 1)

    def test_un_fallo_deshace_el_lote(self):
        conn = ConnFalsa()

        def ev(cur, sql, filas, **kw):
            if "objetivo_fuentes" in sql:
                raise RuntimeError("FK")
            return [(1,)]
        with mock.patch.object(rc, "execute_values", side_effect=ev), self.assertRaises(RuntimeError):
            rc.Salida(conn, mock.Mock(), "m1").guardar([(conv(1), res(fuentes=[11]))], [])
        self.assertEqual((conn.commits, conn.rollbacks), (0, 1))

    def test_pasada_de_cambios_rehace_todo_con_la_huella_nueva(self):
        conn, ejecucion = ConnFalsa(), mock.Mock()
        salida = rc.Salida(conn, ejecucion, "m1")
        salida.modo = "cambios"
        with mock.patch.object(rc, "execute_values", side_effect=escritas(1)) as ev:
            salida.guardar([(conv(1, [(11, "objeto", "o")], huella="nueva"),
                             res("T", "R.", "O.", [11]))],
                           [(conv(2), ValueError("x"))])
        actualizar, fuentes = ev.call_args_list
        sql = actualizar.args[1]
        self.assertIn("c.titulo IS NOT NULL", sql)
        self.assertNotIn("c.titulo IS NULL", sql)
        self.assertIn("titulo = v.titulo", sql)
        self.assertEqual(actualizar.args[2], [(1, "T", "R.", resumen.version("m1"), "O.", "bases", "nueva")])
        self.assertEqual(fuentes.args[2], [(1, 11, 1)])
        self.assertEqual((salida.rehechas, salida.guardadas, salida.completados), (1, 0, 0))
        args, kwargs = ejecucion.registrar.call_args
        self.assertEqual((args[0], kwargs["convocatoria_id"], kwargs["contexto"]["pasada"]),
                         ("resumen", 2, "cambios"))

    def test_objetivo_sin_cita_habiendo_bases_es_error_objetivo(self):
        ejecucion = mock.Mock()
        salida = rc.Salida(ConnFalsa(1), ejecucion, "m1")
        with mock.patch.object(rc, "execute_values"):
            salida.guardar([(conv(1, [(11, "objeto", "o")]), res(objetivo="De BDNS.")),
                            (conv(2), res(objetivo=None))], [])
        etapas = [(c.args[0], c.kwargs["convocatoria_id"]) for c in ejecucion.registrar.call_args_list]
        self.assertEqual(etapas, [("objetivo", 1), ("objetivo", 2)])
        self.assertEqual((salida.incompletos, salida.errores), (2, 0))

    def test_pasada_del_objetivo_solo_toca_el_objetivo(self):
        conn, ejecucion = ConnFalsa(), mock.Mock()
        salida = rc.Salida(conn, ejecucion, "m1")
        salida.modo = "objetivo"
        with mock.patch.object(rc, "execute_values", side_effect=escritas(1)) as ev:
            salida.guardar([(conv(1, [(11, "objeto", "o")]), res("T", "R.", "O.", [11]))],
                           [(conv(2), ValueError("x"))])
        llamada, fuentes = ev.call_args_list
        sql = llamada.args[1]
        self.assertNotIn("titulo =", sql)
        self.assertNotIn("resumen =", sql)
        self.assertNotIn("resumen_huella", sql)
        self.assertIn("c.titulo IS NOT NULL", sql)
        self.assertIn("c.objetivo_origen = 'bdns' AND v.origen = 'bases'", sql)   # nunca bdns por bdns
        self.assertIn("c.objetivo_origen = 'bases'", sql)                         # bases sin fuentes
        self.assertIn("NOT EXISTS (SELECT 1 FROM objetivo_fuentes f", sql)
        self.assertEqual(llamada.args[2], [(1, "O.", "bases")])
        self.assertEqual(fuentes.args[2], [(1, 11, 1)])
        self.assertEqual((salida.completados, salida.guardadas), (1, 0))
        self.assertEqual(ejecucion.registrar.call_args.args[0], "objetivo")

    def test_sin_resultados_no_hace_update(self):
        conn = ConnFalsa()
        with mock.patch.object(rc, "execute_values") as ev:
            rc.Salida(conn, mock.Mock(), "m1").guardar([], [])
        ev.assert_not_called()
        self.assertEqual(conn.commits, 0)

    def test_ensayo_escribe_csv_sin_tocar_la_base(self):
        conn = ConnFalsa()
        with tempfile.TemporaryDirectory() as d:
            ruta = os.path.join(d, "ensayo.csv")
            salida = rc.Salida(conn, None, "m1", ruta)
            with mock.patch.object(rc, "execute_values") as ev, silencio():
                salida.guardar([(conv(1, [(5, "objeto", "Objeto:  o"), (6, "cuantia", "c")]),
                                 res("T", "R.", "O.", [5]))],
                               [(conv(2), ValueError("x"))])
                salida.cerrar(ruta)
            ev.assert_not_called()
            self.assertEqual(conn.commits, 0)
            with open(ruta, encoding="utf-8") as f:
                (fila,) = list(csv.DictReader(f))
        self.assertEqual((fila["codigo_bdns"], fila["titulo"], fila["resumen"], fila["bloques"]),
                         ("900001", "T", "R.", "cuantia,objeto"))
        self.assertEqual(fila["descripcion"], "Extracto 1")
        self.assertEqual((fila["objetivo"], fila["objetivo_fuentes"], fila["texto_citado"]),
                         ("O.", "5", "Objeto: o"))
        self.assertEqual((fila["modo"], fila["objetivo_origen"]), ("nuevas", "bases"))
        self.assertEqual(fila["resumen_version"], resumen.version("m1"))
        self.assertEqual(salida.errores, 1)


class RecorrerTest(unittest.TestCase):
    def test_lotes_por_id_y_limite(self):
        sel = SelectorFalso([conv(i) for i in (5, 1, 9, 3, 7)], lote=2)
        vistos = []

        def lote(filas):
            vistos.append([f["id"] for f in filas])
            return [], [], None
        salida = mock.Mock()
        with silencio():
            self.assertIsNone(rc.recorrer(sel, lote, salida, limite=3))
        self.assertEqual(vistos, [[1, 3], [5]])
        self.assertEqual(salida.guardar.call_count, 2)

    def test_servicio_cae_a_mitad_guarda_lo_hecho_y_para(self):
        for error in (resumen.ServicioNoDisponible("x"), resumen.AccesoDenegado("y")):
            with self.subTest(error=type(error).__name__):
                sel = SelectorFalso([conv(i) for i in range(1, 7)], lote=2)
                hecho = [(conv(1), res())]
                salida = mock.Mock()
                with silencio():
                    self.assertIs(rc.recorrer(sel, lambda filas: (hecho, [], error), salida), error)
                salida.guardar.assert_called_once_with(hecho, [])


class EjecutarTest(unittest.TestCase):
    def args(self, **kw):
        base = dict(desde=date(2026, 11, 11), limite=None, codigo=None, lote=50, hilos=2, ensayo=None)
        return SimpleNamespace(**dict(base, **kw))

    def test_siembra_y_tres_pasadas_en_orden_con_el_corte_y_la_configuracion(self):
        conn = ConnFalsa()
        with mock.patch.object(rc, "Selector") as sel, \
                mock.patch.object(rc, "recorrer", return_value=None) as rec, silencio():
            codigo = rc.ejecutar(conn, None, self.args(codigo="931851"), CONFIG)
        self.assertEqual(codigo, 0)
        conn.cur.execute.assert_called_once_with(rc.SQL_SIEMBRA)     # sin LLM, antes de las pasadas
        self.assertEqual(conn.commits, 1)
        self.assertEqual([c.kwargs["modo"] for c in sel.call_args_list], ["cambios", "objetivo", "nuevas"])
        self.assertEqual(sel.call_args.args[1], date(2026, 11, 11))
        self.assertEqual(sel.call_args.kwargs["codigo"], "931851")
        self.assertEqual(rec.call_count, 3)

    def test_ensayo_no_siembra(self):
        conn = ConnFalsa()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(rc, "Selector"), \
                mock.patch.object(rc, "recorrer", return_value=None), silencio():
            rc.ejecutar(conn, None, self.args(ensayo=os.path.join(d, "e.csv")), CONFIG)
        conn.cur.execute.assert_not_called()
        self.assertEqual(conn.commits, 0)

    def test_el_limite_cuenta_las_tres_pasadas(self):
        resumir = mock.Mock(return_value=res())
        selectores = {"cambios": SelectorFalso([conv(1)]),
                      "objetivo": SelectorFalso([conv(2), conv(3)]),
                      "nuevas": SelectorFalso([conv(4), conv(5), conv(6)])}
        for limite, esperados in ((4, [1, 2, 3, 4]), (2, [1, 2])):
            with self.subTest(limite=limite), \
                    mock.patch.object(rc, "Selector", side_effect=lambda *a, modo, **k: selectores[modo]), \
                    mock.patch.object(rc, "execute_values", side_effect=escritas()), silencio():
                resumir.reset_mock()
                rc.ejecutar(ConnFalsa(), mock.Mock(), self.args(limite=limite), CONFIG, resumir=resumir)
            self.assertEqual([c.args[1]["id"] for c in resumir.call_args_list], esperados)

    def test_resumir_recibe_la_configuracion(self):
        resumir = mock.Mock(return_value=res())
        selectores = {"cambios": SelectorFalso([]), "objetivo": SelectorFalso([]),
                      "nuevas": SelectorFalso([conv(1)])}
        with mock.patch.object(rc, "Selector", side_effect=lambda *a, modo, **k: selectores[modo]), \
                mock.patch.object(rc, "execute_values", side_effect=escritas(1)), silencio():
            self.assertEqual(rc.ejecutar(ConnFalsa(1), mock.Mock(), self.args(), CONFIG,
                                         resumir=resumir), 0)
        self.assertIs(resumir.call_args.args[0], CONFIG)
        self.assertEqual(resumir.call_args.args[1]["id"], 1)

    def test_codigo_segun_la_parada(self):
        for caido, esperado in ((resumen.ServicioNoDisponible("x"), 0),
                                (resumen.AccesoDenegado("401"), 1)):
            with self.subTest(caido=type(caido).__name__), \
                    mock.patch.object(rc, "Selector") as sel, \
                    mock.patch.object(rc, "recorrer", return_value=caido), silencio():
                self.assertEqual(rc.ejecutar(ConnFalsa(), mock.Mock(), self.args(), CONFIG), esperado)
                self.assertEqual(sel.call_count, 1)             # no sigue con la otra pasada


class SelectorTest(unittest.TestCase):
    def test_filtros(self):
        sel = rc.Selector(mock.Mock(), date(2026, 11, 11))
        w = sel.where
        self.assertIn("c.titulo IS NULL", w)
        self.assertIn("c.created_at >= %(desde)s", w)
        self.assertIn("c.estado_vigencia <> 'Abierta'", w)
        self.assertIn("make_interval(days => %(espera)s)", w)
        self.assertIn("dc.bloque IS NULL", w)
        self.assertIn("e.etapa = 'documento'", w)
        self.assertIn("e.etapa = 'resumen' AND e.estado = 'pendiente'", w)
        self.assertNotIn("codigo_bdns", w)
        self.assertNotIn("objetivo", w)
        self.assertEqual(sel.params["espera"], resumen.ESPERA_DIAS)
        self.assertEqual(sel.params["max_intentos"], rc.MAX_INTENTOS)
        self.assertIn("c.codigo_bdns = %(codigo)s", rc.Selector(mock.Mock(), date.today(), codigo="1").where)

    def test_filtros_de_la_pasada_del_objetivo(self):
        w = rc.Selector(mock.Mock(), date(2026, 11, 11), modo="objetivo").where
        self.assertIn("c.titulo IS NOT NULL", w)
        self.assertIn("c.created_at >= %(desde)s", w)
        self.assertIn("c.objetivo IS NULL", w)
        self.assertIn("c.objetivo_origen = 'bdns'", w)
        self.assertIn("dc.bloque = ANY(%(bloques)s)", w)
        self.assertIn("make_interval(days => %(espera)s)", w)            # misma espera
        self.assertIn("e.etapa = 'objetivo' AND e.estado = 'pendiente'", w)
        self.assertNotIn("e.etapa = 'resumen'", w)
        # objetivo 'bases' que se quedó sin fuentes (se borraron sus documentos)
        self.assertIn("c.objetivo_origen = 'bases'", w)
        self.assertIn("NOT EXISTS (SELECT 1 FROM objetivo_fuentes f WHERE f.convocatoria_id = c.id)", w)

    def test_filtros_de_la_pasada_de_cambios(self):
        w = rc.Selector(mock.Mock(), date(2026, 11, 11), modo="cambios").where
        self.assertIn("c.titulo IS NOT NULL", w)
        self.assertIn("c.created_at >= %(desde)s", w)
        self.assertIn("c.resumen_huella IS NOT NULL", w)                # sin sembrar no es un cambio
        self.assertIn(f"c.resumen_huella <> {resumen.SQL_HUELLA}", w)
        self.assertIn("make_interval(days => %(espera)s)", w)            # misma espera
        self.assertIn("e.etapa = 'resumen' AND e.estado = 'pendiente'", w)  # mismo tope que las nuevas
        self.assertNotIn("e.etapa = 'objetivo'", w)

    def test_la_entrada_trae_la_huella_de_los_datos(self):
        self.assertIn(f"{resumen.SQL_HUELLA} AS huella", rc.SQL_LOTE)
        self.assertIn(resumen.SQL_HUELLA, rc.SQL_SIEMBRA)
        self.assertIn("c.resumen_huella IS NULL", rc.SQL_SIEMBRA)
        self.assertIn("c.titulo IS NOT NULL", rc.SQL_SIEMBRA)

    def test_lote_une_fragmentos_por_convocatoria(self):
        cur = mock.Mock()
        cur.description = [("id",), ("codigo_bdns",)]
        cur.fetchall.side_effect = [[(1, "a"), (2, "b")],
                                    [(1, 50, "objeto", "o1"), (1, 51, "cuantia", "c1")]]
        filas = rc.Selector(cur, date(2026, 11, 11)).lote(0)
        self.assertEqual(filas[0]["fragmentos"], [(50, "objeto", "o1"), (51, "cuantia", "c1")])
        self.assertEqual(filas[1]["fragmentos"], [])
        params = cur.execute.call_args_list[1].args[1]
        self.assertEqual(params["ids"], [1, 2])
        self.assertEqual(params["bloques"], list(resumen.BLOQUES_ENTRADA))

    def test_lote_vacio_no_pide_fragmentos(self):
        cur = mock.Mock(description=[("id",)])
        cur.fetchall.return_value = []
        self.assertEqual(rc.Selector(cur, date.today()).lote(0), [])
        self.assertEqual(cur.execute.call_count, 1)


class HuellaTest(unittest.TestCase):
    def test_datos_clave(self):
        h = resumen.SQL_HUELLA
        for campo in ("presupuesto_total", "descripcion", "fecha_inicio_solicitud",
                      "fecha_fin_solicitud", "text_inicio", "text_fin", "beneficiarios_ids"):
            self.assertIn(f"c.{campo}", h)
        for campo in ("estado_vigencia", "regiones_ids", "sectores_ids", "descripcion_leng"):
            self.assertNotIn(campo, h)
        self.assertTrue(h.startswith("md5("))
        self.assertNotIn("%", h)                     # va dentro de sentencias con parámetros


if __name__ == "__main__":
    unittest.main()
