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


if __name__ == "__main__":
    unittest.main()
