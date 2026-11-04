"""Conexión a PostgreSQL con psycopg2 (sustituye a RPA.Database).

Mantiene la semántica que tenía RPA.Database.query():
- Cada sentencia se confirma por separado (autocommit): un fallo en el
  scoring o el embedding de una convocatoria no deja la conexión abortada
  ni deshace el UPSERT ya hecho.
- Las sentencias que devuelven filas (SELECT, ... RETURNING) devuelven una
  lista de filas; el resto devuelve None.
- Cada fila admite acceso por posición (fila[0], desempaquetado) y por
  nombre de columna (fila['id']) -psycopg2.extras.DictRow-.

Credenciales por variables de entorno (DB_NAME, DB_USER, DB_PASSWORD,
DB_HOST, DB_PORT y, opcional, DB_SSLMODE), que pueden venir de un fichero
.env en la raíz del proyecto (ver .env.example). Nunca en el código.
"""

import os

import psycopg2
from psycopg2.extras import DictCursor
from dotenv import load_dotenv

load_dotenv()


class Database:
    def __init__(self, conn, reconectar=None):
        self._conn = conn
        self._reconectar = reconectar

    def query(self, statement: str, data=None):
        with self._conn.cursor(cursor_factory=DictCursor) as cur:
            cur.execute(statement, data)
            if cur.description is None:
                return None
            return cur.fetchall()

    def asegurar_conexion(self) -> None:
        """Reabre la conexión si el servidor la cerró (p. ej. tras minutos
        inactiva esperando a un LLM). Solo sondea con SELECT 1: nunca
        reintenta una sentencia real, que podría haberse aplicado ya."""
        try:
            with self._conn.cursor() as cur:
                cur.execute("SELECT 1")
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            if self._reconectar is None:
                raise
            self._conn.close()
            self._conn = self._reconectar()

    def close(self) -> None:
        self._conn.close()


def _connect():
    opciones = dict(
        dbname=os.environ.get("DB_NAME", "oceano_azul"),
        user=os.environ.get("DB_USER", "postgres"),
        password=os.environ.get("DB_PASSWORD"),
        host=os.environ.get("DB_HOST", "localhost"),
        port=int(os.environ.get("DB_PORT", "5432")),
        # Keepalives TCP: evitan que un firewall/NAT corte la conexión con el
        # servidor remoto mientras está inactiva.
        keepalives=1, keepalives_idle=60, keepalives_interval=10, keepalives_count=5,
    )
    # Sin DB_SSLMODE, libpq usa su valor por defecto ('prefer').
    if os.environ.get("DB_SSLMODE"):
        opciones["sslmode"] = os.environ["DB_SSLMODE"]
    return psycopg2.connect(**opciones)


def _abrir():
    conn = _connect()
    conn.autocommit = True
    return conn


def conectar() -> Database:
    return Database(_abrir(), reconectar=_abrir)


def conectar_transaccional():
    """Conexión psycopg2 cruda con autocommit APAGADO, con las mismas DB_*.
    Para quien necesita commit/rollback por unidad de trabajo (la ingesta de
    documentos: chunks a medias = documento que se da por procesado). El
    registro de errores NO va por aquí: usa conectar(), en autocommit, para
    que un rollback no se lleve el error."""
    conn = _connect()
    conn.autocommit = False
    return conn
