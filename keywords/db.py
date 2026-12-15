"""Conexión a PostgreSQL con psycopg2 (sustituye a RPA.Database).

Mantiene la semántica que tenía RPA.Database.query():
- Cada sentencia se confirma por separado (autocommit): un fallo en el
  scoring o el embedding de una convocatoria no deja la conexión abortada
  ni deshace el UPSERT ya hecho.
- Las sentencias que devuelven filas (SELECT, ... RETURNING) devuelven una
  lista de filas; el resto devuelve None.
- ejecutar_lote() manda varias filas en UNA sentencia (VALUES %s), con la
  misma regla de devolución.
- Cada fila admite acceso por posición (fila[0], desempaquetado) y por
  nombre de columna (fila['id']) -psycopg2.extras.DictRow-.

Credenciales por variables de entorno (DB_NAME, DB_USER, DB_PASSWORD,
DB_HOST, DB_PORT y, opcional, DB_SSLMODE), que pueden venir de un fichero
.env en la raíz del proyecto (ver .env.example). Nunca en el código.

conectar_plataforma() abre la base de la plataforma IDR (catálogo de
procedimientos) con las mismas variables con prefijo PLATAFORMA_ y en sesión
de solo lectura: el robot nunca escribe allí.
"""

import os

import psycopg2
from psycopg2.extras import DictCursor, execute_values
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

    def ejecutar_lote(self, statement: str, filas, template=None):
        """Una sentencia con una lista VALUES para todas las filas
        (psycopg2.extras.execute_values). `statement` lleva un único %s donde
        va la lista. page_size=len(filas) obliga a que sea UNA sentencia: por
        defecto execute_values parte en páginas de 100, y con autocommit eso
        haría que un lote mayor no fuera atómico.

        Devuelve las filas si la sentencia tiene RETURNING y None si no. Con
        una lista vacía no ejecuta nada y devuelve None."""
        filas = list(filas)
        if not filas:
            return None
        with self._conn.cursor(cursor_factory=DictCursor) as cur:
            execute_values(cur, statement, filas, template=template, page_size=len(filas))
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


def _connect(prefijo: str = "DB_"):
    def var(nombre, defecto=None):
        return os.environ.get(prefijo + nombre, defecto)

    opciones = dict(
        dbname=var("NAME", "oceano_azul"),
        user=var("USER", "postgres"),
        password=var("PASSWORD"),
        host=var("HOST", "localhost"),
        port=int(var("PORT", "5432")),
        # Keepalives TCP: evitan que un firewall/NAT corte la conexión con el
        # servidor remoto mientras está inactiva.
        keepalives=1, keepalives_idle=60, keepalives_interval=10, keepalives_count=5,
    )
    # Sin <prefijo>SSLMODE, libpq usa su valor por defecto ('prefer').
    if var("SSLMODE"):
        opciones["sslmode"] = var("SSLMODE")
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


def conectar_plataforma() -> Database:
    """RETIRADO (2026-12-14): solo la usaba sugerirProcedimiento.py, que ya no se ejecuta.

    Base de la plataforma IDR (PLATAFORMA_DB_*), en autocommit y sesión de
    solo lectura: cualquier escritura la rechaza el servidor. ValueError si
    falta PLATAFORMA_DB_NAME (sin ella se abriría la base por defecto)."""
    if not os.environ.get("PLATAFORMA_DB_NAME"):
        raise ValueError("PLATAFORMA_DB_NAME es obligatoria para leer la base de la plataforma")
    conn = _connect("PLATAFORMA_DB_")
    conn.set_session(readonly=True, autocommit=True)
    return Database(conn)
