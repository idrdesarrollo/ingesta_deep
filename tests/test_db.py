import unittest
from unittest import mock

import psycopg2

from keywords import db as db_mod
from keywords.db import Database


def conexion(falla=False):
    conn = mock.MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    if falla:
        cur.execute.side_effect = psycopg2.OperationalError("server closed the connection")
    return conn


class AsegurarConexionTest(unittest.TestCase):
    def test_conexion_viva_no_reconecta(self):
        reconectar = mock.Mock()
        db = Database(conexion(), reconectar=reconectar)
        db.asegurar_conexion()
        reconectar.assert_not_called()

    def test_conexion_cerrada_reconecta(self):
        caida, nueva = conexion(falla=True), conexion()
        db = Database(caida, reconectar=lambda: nueva)
        db.asegurar_conexion()
        caida.close.assert_called_once()
        self.assertIs(db._conn, nueva)

    def test_sin_reconectar_propaga_el_error(self):
        db = Database(conexion(falla=True))
        with self.assertRaises(psycopg2.OperationalError):
            db.asegurar_conexion()


def conexion_para_lote(description=None, filas=None):
    """Cursor simulado con lo que necesita execute_values: la codificación de
    la conexión y un mogrify que devuelve bytes."""
    conn = mock.MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    cur.connection.encoding = "UTF8"
    cur.mogrify.side_effect = lambda template, args: repr(tuple(args)).encode()
    cur.description = description
    cur.fetchall.return_value = filas
    return conn, cur


class EjecutarLoteTest(unittest.TestCase):
    def test_120_filas_en_una_sola_sentencia(self):
        conn, cur = conexion_para_lote()
        filas = [(i, f"n{i}") for i in range(120)]
        self.assertIsNone(Database(conn).ejecutar_lote("INSERT INTO t (a, b) VALUES %s", filas))
        cur.execute.assert_called_once()
        sentencia = cur.execute.call_args.args[0]
        self.assertTrue(sentencia.startswith(b"INSERT INTO t (a, b) VALUES "))
        self.assertIn(b"(0, 'n0')", sentencia)
        self.assertIn(b"(119, 'n119')", sentencia)
        self.assertEqual(cur.mogrify.call_count, 120)

    def test_lista_vacia_no_ejecuta_nada(self):
        conn, cur = conexion_para_lote()
        self.assertIsNone(Database(conn).ejecutar_lote("INSERT INTO t VALUES %s", []))
        cur.execute.assert_not_called()
        conn.cursor.assert_not_called()

    def test_returning_devuelve_las_filas(self):
        conn, cur = conexion_para_lote(description=[("id",)], filas=[(1,), (2,)])
        filas = Database(conn).ejecutar_lote(
            "INSERT INTO t (a) VALUES %s RETURNING id", iter([(10,), (20,)]), template="(%s)")
        self.assertEqual(filas, [(1,), (2,)])
        cur.execute.assert_called_once()
        self.assertEqual(cur.mogrify.call_args_list[0].args[0], "(%s)")


_ENTORNO = {"DB_NAME": "n", "DB_USER": "u", "DB_PASSWORD": "p",
            "DB_HOST": "h", "DB_PORT": "5433"}


class ConexionesTest(unittest.TestCase):
    def _conectar(self, funcion, entorno):
        with mock.patch.dict(db_mod.os.environ, entorno, clear=True), \
             mock.patch.object(db_mod.psycopg2, "connect") as connect:
            resultado = funcion()
        return resultado, connect

    def test_conectar_sin_cambios(self):
        db, connect = self._conectar(db_mod.conectar, _ENTORNO)
        self.assertIsInstance(db, Database)
        self.assertIs(connect.return_value.autocommit, True)
        kwargs = connect.call_args.kwargs
        self.assertEqual((kwargs["dbname"], kwargs["user"], kwargs["password"],
                          kwargs["host"], kwargs["port"]), ("n", "u", "p", "h", 5433))
        self.assertNotIn("sslmode", kwargs)

    def test_transaccional_apaga_autocommit(self):
        conn, connect = self._conectar(db_mod.conectar_transaccional, _ENTORNO)
        self.assertIs(conn, connect.return_value)
        self.assertIs(conn.autocommit, False)
        self.assertEqual(connect.call_args.kwargs["dbname"], "n")

    def test_sslmode_solo_si_existe_la_variable(self):
        _, connect = self._conectar(db_mod.conectar_transaccional,
                                    {**_ENTORNO, "DB_SSLMODE": "require"})
        self.assertEqual(connect.call_args.kwargs["sslmode"], "require")
        _, connect = self._conectar(db_mod.conectar, {**_ENTORNO, "DB_SSLMODE": "disable"})
        self.assertEqual(connect.call_args.kwargs["sslmode"], "disable")

    def test_plataforma_con_su_prefijo_y_solo_lectura(self):
        entorno = {**_ENTORNO, "PLATAFORMA_DB_NAME": "idr", "PLATAFORMA_DB_USER": "lector",
                   "PLATAFORMA_DB_PASSWORD": "x", "PLATAFORMA_DB_HOST": "ph",
                   "PLATAFORMA_DB_PORT": "6543", "PLATAFORMA_DB_SSLMODE": "require"}
        db, connect = self._conectar(db_mod.conectar_plataforma, entorno)
        self.assertIsInstance(db, Database)
        kwargs = connect.call_args.kwargs
        self.assertEqual((kwargs["dbname"], kwargs["user"], kwargs["password"], kwargs["host"],
                          kwargs["port"], kwargs["sslmode"]),
                         ("idr", "lector", "x", "ph", 6543, "require"))
        connect.return_value.set_session.assert_called_once_with(readonly=True, autocommit=True)

    def test_plataforma_no_usa_las_variables_de_la_ingesta(self):
        _, connect = self._conectar(db_mod.conectar_plataforma,
                                    {**_ENTORNO, "PLATAFORMA_DB_NAME": "idr"})
        kwargs = connect.call_args.kwargs
        self.assertEqual((kwargs["dbname"], kwargs["user"], kwargs["host"], kwargs["port"]),
                         ("idr", "postgres", "localhost", 5432))
        self.assertIsNone(kwargs["password"])

    def test_plataforma_sin_nombre_no_conecta(self):
        with mock.patch.dict(db_mod.os.environ, _ENTORNO, clear=True), \
             mock.patch.object(db_mod.psycopg2, "connect") as connect:
            with self.assertRaises(ValueError):
                db_mod.conectar_plataforma()
        connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
