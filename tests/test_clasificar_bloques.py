"""clasificarBloques.py sin base de datos ni Ollama: selector, conexión y LLM falsos."""
import contextlib
import csv
import io
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import clasificarBloques as cb
from keywords import bloques


def frag(i, seccion=None, texto="texto del fragmento", origen=None, anteriores=()):
    return dict(id=i, documento_id=10, convocatoria_id=20, seccion=seccion, texto=texto,
                bloque_anterior=None, origen_anterior=origen, anteriores=list(anteriores))


class SelectorFalso:
    def __init__(self, filas, lote=2):
        self.filas, self.n = sorted(filas, key=lambda f: f["id"]), lote

    def total(self):
        return len(self.filas)

    def lote(self, ultimo):
        return [f for f in self.filas if f["id"] > ultimo][: self.n]


class ConnFalsa:
    def __init__(self):
        self.commits, self.cur = 0, mock.MagicMock()

    def cursor(self):
        return self.cur

    def commit(self):
        self.commits += 1


def silencio():
    pila = contextlib.ExitStack()
    pila.enter_context(contextlib.redirect_stdout(io.StringIO()))
    pila.enter_context(contextlib.redirect_stderr(io.StringIO()))
    return pila


class ReglasTest(unittest.TestCase):
    def test_solo_con_el_titulo_dentro(self):
        filas = [frag(1, "Artículo 5. Beneficiarios", "Artículo 5. Beneficiarios Podrán…"),
                 frag(2, "Artículo 6. Pago", "…texto del artículo 5"),          # desfase
                 frag(3, None, "sin título")]
        salida = cb.por_reglas(filas)
        self.assertEqual([(f["id"], b, o, v) for f, b, o, v in salida],
                         [(1, "beneficiarios", "titulo", bloques.VERSION_TITULO)])

    def test_version_anterior_sin_bloque_vuelve_a_null(self):
        salida = cb.por_reglas([frag(1, "Artículo 7", "Artículo 7 …", origen="titulo")])
        self.assertEqual([(b, o, v) for _, b, o, v in salida], [(None, None, None)])


class LlmTest(unittest.TestCase):
    def test_clasifica_con_el_titulo_vigente(self):
        vistos = []

        def clasificar(titulo, texto):
            vistos.append(titulo)
            return "pago"
        f = frag(1, "Base 4. Pago", "…del importe máximo.", anteriores=["Base 3. Cuantía"])
        salida, fallos, caido = cb.por_llm([f], clasificar, hilos=2)
        self.assertEqual(vistos, ["Base 3. Cuantía"])
        self.assertEqual([(b, o, v) for _, b, o, v in salida], [("pago", "llm", bloques.version_llm())])
        self.assertEqual((fallos, caido), ([], None))

    def test_fallo_de_un_fragmento_y_ollama_caido(self):
        def clasificar(titulo, texto):
            if texto == "malo":
                raise ValueError("bloque fuera del catálogo")
            if texto == "caido":
                raise bloques.OllamaNoDisponible("connection refused")
            return "otro"
        salida, fallos, caido = cb.por_llm(
            [frag(1, texto="bien"), frag(2, texto="malo"), frag(3, texto="caido")], clasificar)
        self.assertEqual([f["id"] for f, *_ in salida], [1])
        self.assertEqual([f["id"] for f, _ in fallos], [2])
        self.assertIsInstance(caido, bloques.OllamaNoDisponible)


class SalidaTest(unittest.TestCase):
    def test_base_un_update_y_commit_por_lote_y_errores_con_etapa_bloque(self):
        conn, ejecucion = ConnFalsa(), mock.Mock()
        salida = cb.Salida(conn, ejecucion)
        with mock.patch.object(cb, "execute_values") as ev:
            salida.guardar([(frag(1), "pago", "llm", "v"), (frag(2), "otro", "llm", "v")],
                           [(frag(3), ValueError("x"))])
        (llamada,) = ev.call_args_list
        self.assertIn("UPDATE documento_chunks", llamada.args[1])
        self.assertEqual(llamada.args[2], [(1, "pago", "llm", "v"), (2, "otro", "llm", "v")])
        self.assertEqual(conn.commits, 1)
        args, kwargs = ejecucion.registrar.call_args
        self.assertEqual(args[0], "bloque")
        self.assertEqual(kwargs["contexto"]["chunk_id"], 3)
        self.assertEqual((kwargs["documento_id"], kwargs["convocatoria_id"]), (10, 20))

    def test_ensayo_escribe_csv_y_ejemplos_sin_tocar_la_base(self):
        conn = ConnFalsa()
        with tempfile.TemporaryDirectory() as d:
            ruta = os.path.join(d, "ensayo.csv")
            salida = cb.Salida(conn, None, ruta)
            with mock.patch.object(cb, "execute_values") as ev, silencio():
                salida.guardar([(frag(1, "Base 3. Pago"), "pago", "titulo", "titulo-1")],
                               [(frag(2), ValueError("x"))])
                salida.cerrar(ruta)
            ev.assert_not_called()
            self.assertEqual(conn.commits, 0)
            with open(ruta, encoding="utf-8") as f:
                (fila,) = list(csv.DictReader(f))
            self.assertEqual((fila["id"], fila["bloque"]), ("1", "pago"))
            self.assertTrue(os.path.exists(os.path.join(d, "ensayo_leer.txt")))
        self.assertEqual(salida.errores, 1)


class RecorrerTest(unittest.TestCase):
    def test_lotes_reanudables_y_limite(self):
        sel = SelectorFalso([frag(i) for i in (5, 1, 9, 3, 7)], lote=2)
        vistos = []

        def lote(filas):
            vistos.append([f["id"] for f in filas])
            return [], [], None
        salida = mock.Mock()
        with silencio():
            self.assertTrue(cb.recorrer(sel, lote, salida, limite=4))
        self.assertEqual(vistos, [[1, 3], [5, 7]])                   # por id, sin pasar de 4
        self.assertEqual(salida.guardar.call_count, 2)

    def test_se_para_si_ollama_cae(self):
        sel = SelectorFalso([frag(i) for i in range(1, 7)], lote=2)
        llamadas = []

        def lote(filas):
            llamadas.append(1)
            return [], [], bloques.OllamaNoDisponible("caído")
        with silencio():
            self.assertFalse(cb.recorrer(sel, lote, mock.Mock()))
        self.assertEqual(len(llamadas), 1)


class EjecutarTest(unittest.TestCase):
    def args(self, **kw):
        base = dict(pasada="llm", limite=None, muestra=None, desde_id=0, lote=500,
                    hilos=2, ensayo=None)
        return SimpleNamespace(**dict(base, **kw))

    def test_ollama_no_responde_aviso_y_codigo_0(self):
        conn = ConnFalsa()

        def comprobar():
            raise bloques.OllamaNoDisponible("Ollama no responde")
        clasificar = mock.Mock()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            codigo = cb.ejecutar(conn, mock.Mock(), self.args(), clasificar=clasificar,
                                 comprobar=comprobar)
        self.assertEqual(codigo, 0)
        clasificar.assert_not_called()
        self.assertIn("[AVISO]", out.getvalue())
        self.assertEqual(conn.commits, 0)

    def test_diaria_hace_reglas_aunque_ollama_no_responda(self):
        conn = ConnFalsa()
        conn.cur.fetchone.return_value = (0,)                     # nada pendiente de reglas
        with mock.patch.object(cb, "Selector", wraps=cb.Selector) as sel, silencio():
            codigo = cb.ejecutar(conn, None, self.args(pasada="diaria", desde_id=154940),
                                 comprobar=mock.Mock(side_effect=bloques.OllamaNoDisponible("x")))
        self.assertEqual(codigo, 0)
        (llamada,) = sel.call_args_list
        self.assertEqual(llamada.args[1:3], ("reglas", bloques.VERSION_TITULO))
        self.assertEqual(llamada.kwargs["desde_id"], 154940)


class SelectorTest(unittest.TestCase):
    def test_filtros(self):
        sel = cb.Selector(mock.Mock(), "llm", "v1", desde_id=7, ids=[1, 2], excluir=[3])
        self.assertIn("dc.bloque IS NULL", sel.where)
        self.assertIn("dc.bloque_origen = 'llm'", sel.where)
        self.assertIn("dc.id > %(desde_id)s", sel.where)
        self.assertIn("dc.id = ANY(%(ids)s)", sel.where)
        self.assertIn("NOT (dc.id = ANY(%(excluir)s))", sel.where)
        self.assertEqual(sel.params["version"], "v1")
        reglas = cb.Selector(mock.Mock(), "reglas", "titulo-1")
        self.assertIn("dc.bloque_origen = 'titulo'", reglas.where)
        self.assertNotIn("ANY", reglas.where)


if __name__ == "__main__":
    unittest.main()
