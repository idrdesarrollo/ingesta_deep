"""Bloque de la ficha v2 de cada fragmento (documento_chunks.bloque, migración 011).

La ingesta de documentos ya guarda el bloque por reglas cuando el título está
dentro del propio fragmento. Esta tarea hace el resto, con las mismas
funciones de keywords/bloques.py (un solo prompt, un solo catálogo):

  --pasada reglas   reglas por título (sin LLM), solo fragmentos con el título
                    dentro. Recalcula también lo que tenga otra VERSION_TITULO.
  --pasada llm      LLM local (Ollama) sobre los fragmentos sin bloque, y sobre
                    los del LLM con otra versión (prompt o modelo).
  --pasada diaria   reglas + llm, solo fragmentos con id > --desde-id. Es el
                    paso de ejecutar_ingesta.bat, con tope (--limite).

Reanudable: recorre WHERE <pendiente> AND id > <último> ORDER BY id en lotes
(--lote, 500) con commit por lote; si se corta, la siguiente ejecución sigue
por donde iba. Una línea de log por lote: procesados, fragmentos/s, tiempo
restante.

--ensayo CSV: abre la base en solo lectura y escribe lo que haría en el CSV
(y 50 ejemplos al azar en <CSV>_leer.txt). No escribe en la base, tampoco
errores.

Ollama sin responder (o sin el modelo): aviso y código 0, sin registrar nada;
los fragmentos siguen en NULL y se recogen en la siguiente ejecución. Un fallo
de un fragmento se registra en errores_procesamiento (etapa 'bloque',
migración 012) y el fragmento se deja de intentar tras MAX_INTENTOS fallos
pendientes.

Uso:
    python clasificarBloques.py --pasada reglas --ensayo reglas.csv
    python clasificarBloques.py --pasada reglas
    python clasificarBloques.py --pasada llm --muestra 1000 --ensayo muestra.csv
    python clasificarBloques.py --pasada llm
    python clasificarBloques.py --pasada diaria --desde-id 154940 --limite 10000
"""
import argparse
import csv
import random
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from psycopg2.extras import execute_values

from keywords import bloques
from keywords.db import conectar, conectar_transaccional
from keywords.registro_errores import Ejecucion

TAREA = "clasificarBloques"
LOTE = 500
HILOS = 8                 # peticiones a la vez a Ollama (OLLAMA_NUM_PARALLEL del servidor)
MAX_INTENTOS = 3          # fallos 'bloque' pendientes tras los que un fragmento se deja de intentar
N_LEER = 50               # ejemplos al azar que el ensayo deja para leer a mano

PENDIENTE = {
    "reglas": "(dc.bloque IS NULL OR (dc.bloque_origen = 'titulo' "
              "AND dc.bloque_version IS DISTINCT FROM %(version)s))",
    "llm": "(dc.bloque IS NULL OR (dc.bloque_origen = 'llm' "
           "AND dc.bloque_version IS DISTINCT FROM %(version)s))",
}

# Etiquetas de los fragmentos anteriores del documento (del más cercano al más
# lejano): de ahí sale el título que se le pasa al LLM (bloques.titulo_vigente).
_ANTERIORES = """
    ARRAY(SELECT p.seccion FROM documento_chunks p
          WHERE p.convocatoria_id = dc.convocatoria_id AND p.documento_id = dc.documento_id
            AND p.orden < dc.orden AND p.seccion IS NOT NULL
          ORDER BY p.orden DESC LIMIT 30)"""

SQL_ACTUALIZAR = """
    UPDATE documento_chunks dc
    SET bloque = v.bloque, bloque_origen = v.origen, bloque_version = v.version
    FROM (VALUES %s) AS v(id, bloque, origen, version)
    WHERE dc.id = v.id"""

SQL_EXCLUIDOS = """
    SELECT (contexto->>'chunk_id')::bigint FROM errores_procesamiento
    WHERE etapa = 'bloque' AND estado = 'pendiente' AND contexto ? 'chunk_id'
    GROUP BY 1 HAVING count(*) >= %s"""

CAMPOS_CSV = ["id", "documento_id", "convocatoria_id", "bloque", "bloque_origen",
              "bloque_version", "bloque_anterior", "titulo", "seccion", "texto"]


class Selector:
    """Recorre por lotes los fragmentos pendientes de una pasada, por id."""

    def __init__(self, cur, pasada, version, *, desde_id=0, ids=None, excluir=(), lote=LOTE):
        filtro = [PENDIENTE[pasada], "dc.id > %(desde_id)s"]
        if ids is not None:
            filtro.append("dc.id = ANY(%(ids)s)")
        if excluir:
            filtro.append("NOT (dc.id = ANY(%(excluir)s))")
        self.where = " AND ".join(filtro)
        self.params = dict(version=version, desde_id=desde_id, ids=list(ids or []),
                           excluir=list(excluir), lote=lote)
        self.cur, self.pasada = cur, pasada

    def total(self) -> int:
        self.cur.execute(f"SELECT count(*) FROM documento_chunks dc WHERE {self.where}", self.params)
        return self.cur.fetchone()[0]

    def lote(self, ultimo) -> list:
        anteriores = _ANTERIORES if self.pasada == "llm" else "NULL::text[]"
        self.cur.execute(f"""
            SELECT dc.id, dc.documento_id, dc.convocatoria_id, dc.seccion, dc.texto,
                   dc.bloque, dc.bloque_origen, {anteriores} AS anteriores
            FROM documento_chunks dc
            WHERE {self.where} AND dc.id > %(ultimo)s
            ORDER BY dc.id LIMIT %(lote)s""", dict(self.params, ultimo=ultimo))
        return [dict(zip(("id", "documento_id", "convocatoria_id", "seccion", "texto",
                          "bloque_anterior", "origen_anterior", "anteriores"), f))
                for f in self.cur.fetchall()]


def muestra_ids(cur, version, n, desde_id=0) -> list:
    """n fragmentos pendientes del LLM al azar, siempre los mismos (md5 del id)."""
    cur.execute(f"""SELECT dc.id FROM documento_chunks dc
                    WHERE {PENDIENTE['llm']} AND dc.id > %(desde_id)s
                    ORDER BY md5(dc.id::text) LIMIT %(n)s""",
                dict(version=version, desde_id=desde_id, n=n))
    return [f[0] for f in cur.fetchall()]


# --- Clasificación de un lote -------------------------------------------------
def por_reglas(filas) -> list:
    """(fila, bloque, origen, version) a escribir. Si un fragmento de una
    versión anterior de las reglas ya no tiene bloque, vuelve a NULL."""
    salida = []
    for f in filas:
        bloque = bloques.bloque_por_titulo(f["seccion"], f["texto"])
        if bloque:
            salida.append((f, bloque, "titulo", bloques.VERSION_TITULO))
        elif f["origen_anterior"] == "titulo":
            salida.append((f, None, None, None))
    return salida


def por_llm(filas, clasificar, hilos=HILOS):
    """(salida, fallos, caido). `caido` es la excepción OllamaNoDisponible si el
    servidor dejó de responder: lo ya clasificado del lote se escribe igual."""
    version = bloques.version_llm()

    def una(f):
        f["titulo"] = bloques.titulo_vigente(f["seccion"], f["texto"], f["anteriores"] or ())
        try:
            return f, clasificar(f["titulo"], f["texto"]), None
        except Exception as e:                      # OllamaNoDisponible incluida
            return f, None, e

    salida, fallos, caido = [], [], None
    with ThreadPoolExecutor(hilos) as ex:
        for f, bloque, error in ex.map(una, filas):
            if isinstance(error, bloques.OllamaNoDisponible):
                caido = caido or error
            elif error is not None:
                fallos.append((f, error))
            else:
                salida.append((f, bloque, "llm", version))
    return salida, fallos, caido


# --- Bucle por lotes -------------------------------------------------------------
class Salida:
    """Destino de los resultados: la base (commit por lote) o un CSV (ensayo)."""

    def __init__(self, conn, ejecucion, csv_path=None):
        self.conn, self.ejecucion = conn, ejecucion
        self.reparto, self.errores, self.ejemplos = Counter(), 0, []
        self._csv = None
        if csv_path:
            self._fichero = open(csv_path, "w", encoding="utf-8", newline="")
            self._csv = csv.DictWriter(self._fichero, CAMPOS_CSV)
            self._csv.writeheader()

    def guardar(self, salida, fallos):
        for f, bloque, _, _ in salida:
            self.reparto[bloque or "NULL"] += 1
        if self._csv:
            for f, bloque, origen, version in salida:
                fila = dict(id=f["id"], documento_id=f["documento_id"],
                            convocatoria_id=f["convocatoria_id"], bloque=bloque,
                            bloque_origen=origen, bloque_version=version,
                            bloque_anterior=f["bloque_anterior"], titulo=f.get("titulo"),
                            seccion=f["seccion"], texto=" ".join(f["texto"].split())[:300])
                self._csv.writerow(fila)
                self.ejemplos.append(fila)
        elif salida:
            with self.conn.cursor() as cur:
                execute_values(cur, SQL_ACTUALIZAR,
                               [(f["id"], b, o, v) for f, b, o, v in salida],
                               template="(%s::bigint, %s::text, %s::text, %s::text)",
                               page_size=len(salida))
            self.conn.commit()
        for f, error in fallos:
            self.errores += 1
            if self.ejecucion:
                self.ejecucion.registrar(
                    "bloque", error, documento_id=f["documento_id"],
                    convocatoria_id=f["convocatoria_id"],
                    contexto={"chunk_id": f["id"], "modelo": bloques.MODELO_LLM,
                              "version": bloques.version_llm()})
            else:
                print(f"  ✗ fragmento {f['id']}: {type(error).__name__}: {error}",
                      file=sys.stderr, flush=True)

    def cerrar(self, csv_path=None):
        if self._csv:
            self._fichero.close()
            leer = random.Random(101).sample(self.ejemplos, min(N_LEER, len(self.ejemplos)))
            ruta = csv_path.rsplit(".", 1)[0] + "_leer.txt"
            with open(ruta, "w", encoding="utf-8") as f:
                for e in leer:
                    f.write(f"#{e['id']} | {e['bloque']} | título: {e['titulo'] or e['seccion']!r}\n"
                            f"    {e['texto']}\n\n")
            print(f"Ensayo: {csv_path} y {ruta} (nada escrito en la base)")


def _duracion(seg: float) -> str:
    seg = int(seg)
    return f"{seg // 3600} h {seg % 3600 // 60:02d} min" if seg >= 3600 else f"{seg // 60} min {seg % 60:02d} s"


def recorrer(selector, clasificar_lote, salida, *, limite=None, etiqueta="") -> bool:
    """Procesa lotes hasta acabar o llegar a `limite`. False si Ollama cayó."""
    total = selector.total()
    if limite:
        total = min(total, limite)
    print(f"{etiqueta}: {total} fragmentos pendientes", flush=True)
    hechos, ultimo, n, t0 = 0, 0, 0, time.time()
    while hechos < total:
        filas = selector.lote(ultimo)[: total - hechos]
        if not filas:
            break
        res, fallos, caido = clasificar_lote(filas)
        salida.guardar(res, fallos)
        hechos += len(filas)
        ultimo = filas[-1]["id"]
        n += 1
        fps = hechos / max(time.time() - t0, 1e-6)
        print(f"[{datetime.now():%H:%M:%S}] {etiqueta} lote {n}: {hechos}/{total} "
              f"({100 * hechos / max(total, 1):.1f} %) · {fps:.1f} frag/s · "
              f"faltan {_duracion((total - hechos) / fps)} · con bloque {sum(1 for r in res if r[1])}"
              f" · errores {len(fallos)}", flush=True)
        if caido:
            print(f"[AVISO] Ollama dejó de responder: {caido}. Lo pendiente se recoge en la "
                  f"siguiente ejecución.", flush=True)
            return False
    return True


def ejecutar(conn, ejecucion, args, clasificar=bloques.clasificar_llm, comprobar=bloques.comprobar_ollama) -> int:
    salida = Salida(conn, ejecucion, args.ensayo)
    cur = conn.cursor()
    try:
        if args.pasada in ("reglas", "diaria"):
            sel = Selector(cur, "reglas", bloques.VERSION_TITULO, desde_id=args.desde_id, lote=args.lote)
            recorrer(sel, lambda filas: (por_reglas(filas), [], None), salida, etiqueta="reglas")
        if args.pasada in ("llm", "diaria"):
            try:
                comprobar()
            except bloques.OllamaNoDisponible as e:
                print(f"[AVISO] {e}. Se omite la clasificación con LLM; los fragmentos sin "
                      f"bloque se recogen en la siguiente ejecución.", flush=True)
                return 0
            version = bloques.version_llm()
            cur.execute(SQL_EXCLUIDOS, (MAX_INTENTOS,))
            excluir = [f[0] for f in cur.fetchall()]
            ids = muestra_ids(cur, version, args.muestra, args.desde_id) if args.muestra else None
            sel = Selector(cur, "llm", version, desde_id=args.desde_id, ids=ids,
                           excluir=excluir, lote=args.lote)
            print(f"LLM: {bloques.MODELO_LLM} en {bloques.OLLAMA_URL}, {args.hilos} a la vez, "
                  f"versión {version}", flush=True)
            recorrer(sel, lambda filas: por_llm(filas, clasificar, args.hilos), salida,
                     limite=args.limite, etiqueta="llm")
        return 0
    finally:
        cur.close()
        print("Reparto:", ", ".join(f"{b} {n}" for b, n in salida.reparto.most_common()) or "-")
        print(f"Fragmentos con error: {salida.errores}")
        salida.cerrar(args.ensayo)


def argumentos(argv=None):
    p = argparse.ArgumentParser(description="Clasifica el bloque de la ficha de cada fragmento.")
    p.add_argument("--pasada", choices=("reglas", "llm", "diaria"), required=True)
    p.add_argument("--limite", type=int, help="máximo de fragmentos para el LLM en esta ejecución")
    p.add_argument("--muestra", type=int, help="solo LLM: N fragmentos pendientes al azar (reproducible)")
    p.add_argument("--desde-id", type=int, default=0,
                   help="solo fragmentos con id mayor (la pasada diaria no toca lo anterior)")
    p.add_argument("--lote", type=int, default=LOTE)
    p.add_argument("--hilos", type=int, default=HILOS)
    p.add_argument("--ensayo", metavar="CSV", help="no escribe en la base: escribe este CSV")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = argumentos(argv)
    conn = conectar_transaccional()
    if args.ensayo:
        conn.set_session(readonly=True)
        db, ejecucion = None, None
    else:
        db = conectar()
        ejecucion = Ejecucion(db, TAREA)
    try:
        codigo = ejecutar(conn, ejecucion, args)
        if ejecucion:
            ejecucion.resolver_bloques()
        return codigo
    finally:
        if ejecucion:
            print(ejecucion.resumen())
        conn.close()
        if db:
            db.close()


if __name__ == "__main__":
    sys.exit(main())
