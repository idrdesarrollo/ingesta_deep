"""resumirConvocatorias.py sin base de datos ni Ollama: selector, conexión y LLM falsos."""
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
from keywords import resumen


def conv(i, fragmentos=(), **kw):
    f = dict(id=i, codigo_bdns=str(900000 + i), descripcion=f"Extracto {i}",
             estado_vigencia="Abierta", fragmentos=list(fragmentos))
    f.update(kw)
    return f


class SelectorFalso:
    def __init__(self, filas, lote=2):
        self.filas, self.n = sorted(filas, key=lambda f: f["id"]), lote

    def total(self):
        return len(self.filas)

    def lote(self, ultimo):
        return [f for f in self.filas if f["id"] > ultimo][: self.n]


class ConnFalsa:
    def __init__(self, rowcount=0):
        self.commits, self.cur = 0, mock.MagicMock()
        self.cur.__enter__.return_value.rowcount = rowcount

    def cursor(self):
        return self.cur

    def commit(self):
        self.commits += 1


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
            return "Título", "Resumen.", "Objetivo.", [10]
        salida, fallos, caido = rc.por_llm([conv(1, [(10, "objeto", "o")])], resumir, hilos=2)
        self.assertEqual(vistos, [("900001", [(10, "objeto", "o")])])
        self.assertEqual([(f["id"], *r) for f, *r in salida],
                         [(1, "Título", "Resumen.", "Objetivo.", [10])])
        self.assertEqual((fallos, caido), ([], None))

    def test_fallo_de_una_convocatoria_y_ollama_caido(self):
        def resumir(meta, fragmentos):
            if meta["id"] == 2:
                raise ValueError("resumen vacío")
            if meta["id"] == 3:
                raise resumen.OllamaNoDisponible("connection refused")
            return "T", "R.", None, None
        salida, fallos, caido = rc.por_llm([conv(1), conv(2), conv(3)], resumir)
        self.assertEqual([f["id"] for f, *_ in salida], [1])
        self.assertEqual([f["id"] for f, _ in fallos], [2])
        self.assertIsInstance(caido, resumen.OllamaNoDisponible)


class SalidaTest(unittest.TestCase):
    def test_base_un_update_y_commit_por_lote_y_errores_con_etapa_resumen(self):
        conn, ejecucion = ConnFalsa(rowcount=2), mock.Mock()
        salida = rc.Salida(conn, ejecucion)
        with mock.patch.object(rc, "execute_values") as ev:
            salida.guardar([(conv(1), "T1", "R1.", "O1.", [11, 12]), (conv(2), "T2", "R2.", None, None)],
                           [(conv(3), ValueError("vacío"))])
        (llamada,) = ev.call_args_list
        sql = llamada.args[1]
        self.assertIn("UPDATE convocatorias", sql)
        self.assertIn("c.titulo IS NULL", sql)                      # nunca sobrescribe
        self.assertIn("objetivo = v.objetivo, objetivo_fuentes = v.fuentes", sql)
        self.assertIn("%s::bigint[]", llamada.kwargs["template"])
        v = resumen.version()
        self.assertEqual(llamada.args[2], [(1, "T1", "R1.", v, "O1.", [11, 12]),
                                           (2, "T2", "R2.", v, None, None)])
        self.assertEqual(salida.con_objetivo, 1)
        self.assertEqual(conn.commits, 1)
        self.assertEqual(salida.guardadas, 2)
        args, kwargs = ejecucion.registrar.call_args
        self.assertEqual(args[0], "resumen")
        self.assertEqual((kwargs["convocatoria_id"], kwargs["codigo_bdns"]), (3, "900003"))
        self.assertEqual(kwargs["contexto"], {"modelo": resumen.MODELO_LLM, "version": v})

    def test_sin_resultados_no_hace_update(self):
        conn = ConnFalsa()
        with mock.patch.object(rc, "execute_values") as ev:
            rc.Salida(conn, mock.Mock()).guardar([], [])
        ev.assert_not_called()
        self.assertEqual(conn.commits, 0)

    def test_ensayo_escribe_csv_sin_tocar_la_base(self):
        conn = ConnFalsa()
        with tempfile.TemporaryDirectory() as d:
            ruta = os.path.join(d, "ensayo.csv")
            salida = rc.Salida(conn, None, ruta)
            with mock.patch.object(rc, "execute_values") as ev, silencio():
                salida.guardar([(conv(1, [(5, "objeto", "Objeto:  o"), (6, "cuantia", "c")]),
                                 "T", "R.", "O.", [5])],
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
        self.assertEqual(fila["resumen_version"], resumen.version())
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
            self.assertTrue(rc.recorrer(sel, lote, salida, limite=3))
        self.assertEqual(vistos, [[1, 3], [5]])
        self.assertEqual(salida.guardar.call_count, 2)

    def test_ollama_cae_a_mitad_guarda_lo_hecho_y_para(self):
        sel = SelectorFalso([conv(i) for i in range(1, 7)], lote=2)
        hecho = [(conv(1), "T", "R.", None, None)]
        salida = mock.Mock()
        with silencio():
            self.assertFalse(rc.recorrer(sel, lambda filas: (hecho, [], resumen.OllamaNoDisponible("x")),
                                         salida))
        salida.guardar.assert_called_once_with(hecho, [])


class EjecutarTest(unittest.TestCase):
    def args(self, **kw):
        base = dict(desde=date(2026, 11, 11), limite=None, codigo=None, lote=50, hilos=2, ensayo=None)
        return SimpleNamespace(**dict(base, **kw))

    def test_ollama_no_responde_aviso_y_codigo_0(self):
        conn, ejecucion, resumir = ConnFalsa(), mock.Mock(), mock.Mock()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            codigo = rc.ejecutar(conn, ejecucion, self.args(), resumir=resumir,
                                 comprobar=mock.Mock(side_effect=resumen.OllamaNoDisponible("no")))
        self.assertEqual(codigo, 0)
        self.assertIn("[AVISO]", out.getvalue())
        resumir.assert_not_called()
        ejecucion.registrar.assert_not_called()
        self.assertEqual(conn.commits, 0)
        conn.cur.execute.assert_not_called()

    def test_ejecuta_con_el_corte_y_el_limite(self):
        conn = ConnFalsa()
        with mock.patch.object(rc, "Selector") as sel, \
                mock.patch.object(rc, "recorrer") as rec, silencio():
            codigo = rc.ejecutar(conn, None, self.args(limite=7, codigo="931851"),
                                 comprobar=mock.Mock())
        self.assertEqual(codigo, 0)
        self.assertEqual(sel.call_args.args[1], date(2026, 11, 11))
        self.assertEqual(sel.call_args.kwargs["codigo"], "931851")
        self.assertEqual(rec.call_args.kwargs["limite"], 7)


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
        self.assertEqual(sel.params["espera"], resumen.ESPERA_DIAS)
        self.assertEqual(sel.params["max_intentos"], rc.MAX_INTENTOS)
        self.assertIn("c.codigo_bdns = %(codigo)s", rc.Selector(mock.Mock(), date.today(), codigo="1").where)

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


if __name__ == "__main__":
    unittest.main()
