"""Título corto, resumen y objetivo de las convocatorias nuevas (migraciones 013, 015 y 016).

Rellena convocatorias.titulo, resumen, resumen_version, objetivo,
objetivo_fuentes y objetivo_origen con el LLM de la estandarización
(OpenRouter, LLM_MODELO; keywords/resumen.py) a partir de los metadatos de
BDNS y del comienzo de los fragmentos de los bloques objeto, beneficiarios y
cuantia. El objetivo siempre se pone: de las bases con los ids de los
fragmentos que cita (origen 'bases') o, si no hay bases o no lo dicen, de los
datos de BDNS (origen 'bdns', sin fuentes).

Dos pasadas por ejecución, en este orden:
1. objetivo: convocatorias ya resumidas sin objetivo, o con objetivo 'bdns'
   que ahora tienen fragmentos (los documentos llegaron después). Rehace SOLO
   el objetivo; el título y el resumen no se tocan. Un objetivo 'bdns' no se
   cambia por otro 'bdns'.
2. nuevas: sin titulo; título, resumen y objetivo.
Un objetivo que sigue sin ser definitivo (resumen.objetivo_incompleto) se
registra como error 'objetivo' y se reintenta en las ejecuciones siguientes
hasta MAX_INTENTOS pendientes.

- Solo convocatorias nuevas: sin titulo y con created_at >= --desde
  (obligatoria). Las anteriores no se tocan nunca.
- Una sola vez: el UPDATE exige titulo IS NULL; ni esta tarea ni la ingesta
  vuelven a escribir un título ya guardado.
- Espera a los documentos: una convocatoria Abierta se resume cuando todos
  sus documentos tienen fragmentos (o un error 'documento') y ninguno de sus
  fragmentos está pendiente de bloque, o cuando han pasado
  resumen.ESPERA_DIAS desde que entró. Las que no están abiertas no esperan:
  la ingesta no procesa sus documentos.

--limite cuenta las dos pasadas juntas. Por lotes de --lote (50) por id, con commit por lote: si se corta, la
siguiente ejecución sigue con lo pendiente. Una línea de log por lote.

Configuración (OPENROUTER_API_KEY, LLM_MODELO... de .env) no válida, o
LLM_PROVEEDOR=simulado: código 2 sin conectar a la base. OpenRouter sin
responder (red, 429, 5xx): aviso y código 0, sin registrar nada; lo pendiente
se recoge en la siguiente ejecución. Clave rechazada o sin crédito (401, 402,
403): para con código 1. Un fallo de una convocatoria se registra en
errores_procesamiento (etapa 'resumen' en la pasada de nuevas, 'objetivo' en
la del objetivo) y se deja de intentar tras MAX_INTENTOS fallos pendientes. Al final, tokens y coste de la ejecución.

--ensayo CSV: abre la base en solo lectura y escribe lo que haría en el CSV.
No escribe en la base, tampoco errores (pero llama al LLM: tiene coste).

Uso:
    python resumirConvocatorias.py --desde 2026-11-11 --limite 100 --ensayo resumen.csv
    python resumirConvocatorias.py --desde 2026-11-11 --limite 1000
    python resumirConvocatorias.py --desde 2026-11-11 --codigo 931851
"""
import argparse
import csv
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

from psycopg2.extras import execute_values

from keywords import llm_estandarizador as llm
from keywords import resumen
from keywords.db import conectar, conectar_transaccional
from keywords.registro_errores import Ejecucion

TAREA = "resumirConvocatorias"
LOTE = 50
HILOS = 8                 # peticiones a la vez a OpenRouter
MAX_INTENTOS = 3          # fallos pendientes ('resumen' u 'objetivo') tras los que se deja de intentar
MAX_FRAGMENTOS = 4        # fragmentos por bloque que se leen (el texto se corta en resumen.entrada)

# Lista: sus documentos ya están (o no los espera). Ver la docstring y design.md §4.
LISTA = """
    (c.estado_vigencia <> 'Abierta'
         OR c.created_at < now() - make_interval(days => %(espera)s)
         OR (NOT EXISTS (SELECT 1 FROM documentos d
                         WHERE d.convocatoria_id = c.id AND d.url IS NOT NULL
                           AND NOT EXISTS (SELECT 1 FROM documento_chunks dc
                                           WHERE dc.documento_id = d.id)
                           AND NOT EXISTS (SELECT 1 FROM errores_procesamiento e
                                           WHERE e.etapa = 'documento' AND e.documento_id = d.id))
             AND NOT EXISTS (SELECT 1 FROM documento_chunks dc
                             WHERE dc.convocatoria_id = c.id AND dc.bloque IS NULL)))"""


def _sin_tope(etapa: str) -> str:
    return f"""c.id NOT IN (SELECT e.convocatoria_id FROM errores_procesamiento e
                     WHERE e.etapa = '{etapa}' AND e.estado = 'pendiente'
                       AND e.convocatoria_id IS NOT NULL
                     GROUP BY e.convocatoria_id HAVING count(*) >= %(max_intentos)s)"""


# Por pasada (modo): qué está pendiente. Las dos exigen LISTA y el tope de errores.
PENDIENTE = {
    "nuevas": f"""
    c.titulo IS NULL
    AND c.created_at >= %(desde)s
    AND {LISTA}
    AND {_sin_tope('resumen')}""",
    "objetivo": f"""
    c.titulo IS NOT NULL
    AND c.created_at >= %(desde)s
    AND (c.objetivo IS NULL
         OR (c.objetivo_origen = 'bdns'
             AND EXISTS (SELECT 1 FROM documento_chunks dc
                         WHERE dc.convocatoria_id = c.id AND dc.bloque = ANY(%(bloques)s))))
    AND {LISTA}
    AND {_sin_tope('objetivo')}""",
}
ETAPA = {"nuevas": "resumen", "objetivo": "objetivo"}

_NOMBRES = "ARRAY(SELECT ci.nombre FROM catalogo_items ci WHERE ci.id = ANY(c.{col}) ORDER BY ci.nombre)"

SQL_LOTE = f"""
    SELECT c.id, c.codigo_bdns, c.descripcion,
           concat_ws(' > ', o.nivel1, o.nivel2, o.nivel3) AS organo,
           f.nombre AS finalidad, c.presupuesto_total, c.estado_vigencia,
           c.fecha_inicio_solicitud, c.fecha_fin_solicitud, c.fecha_inicio_origen, c.fecha_fin_origen,
           c.text_inicio, c.text_fin,
           c.abierto_indefinido,
           {_NOMBRES.format(col='beneficiarios_ids')} AS beneficiarios,
           {_NOMBRES.format(col='sectores_ids')} AS sectores,
           {_NOMBRES.format(col='regiones_ids')} AS regiones,
           {_NOMBRES.format(col='instrumentos_ids')} AS instrumentos
    FROM convocatorias c
    LEFT JOIN organos o ON o.id = c.organo_id
    LEFT JOIN catalogo_items f ON f.id = c.finalidad_id
    WHERE {{where}} AND c.id > %(ultimo)s
    ORDER BY c.id LIMIT %(lote)s"""

SQL_FRAGMENTOS = """
    SELECT convocatoria_id, id, bloque, texto FROM (
        SELECT dc.convocatoria_id, dc.id, dc.bloque, dc.texto, dc.documento_id, dc.orden,
               row_number() OVER (PARTITION BY dc.convocatoria_id, dc.bloque
                                  ORDER BY dc.documento_id, dc.orden) AS n
        FROM documento_chunks dc
        WHERE dc.convocatoria_id = ANY(%(ids)s) AND dc.bloque = ANY(%(bloques)s)) t
    WHERE n <= %(max_fragmentos)s
    ORDER BY convocatoria_id, documento_id, orden"""

SQL_ACTUALIZAR = """
    UPDATE convocatorias c
    SET titulo = v.titulo, resumen = v.resumen, resumen_version = v.version,
        objetivo = v.objetivo, objetivo_fuentes = v.fuentes, objetivo_origen = v.origen
    FROM (VALUES %s) AS v(id, titulo, resumen, version, objetivo, fuentes, origen)
    WHERE c.id = v.id AND c.titulo IS NULL"""
PLANTILLA = "(%s::bigint, %s::text, %s::text, %s::text, %s::text, %s::bigint[], %s::text)"

# Solo el objetivo; nunca un 'bdns' por otro 'bdns'.
SQL_OBJETIVO = """
    UPDATE convocatorias c
    SET objetivo = v.objetivo, objetivo_fuentes = v.fuentes, objetivo_origen = v.origen
    FROM (VALUES %s) AS v(id, objetivo, fuentes, origen)
    WHERE c.id = v.id AND c.titulo IS NOT NULL AND v.objetivo IS NOT NULL
      AND (c.objetivo IS NULL OR (c.objetivo_origen = 'bdns' AND v.origen = 'bases'))"""
PLANTILLA_OBJETIVO = "(%s::bigint, %s::text, %s::bigint[], %s::text)"

CAMPOS_CSV = ["modo", "id", "codigo_bdns", "estado_vigencia", "bloques", "descripcion",
              "titulo", "resumen", "objetivo", "objetivo_origen", "objetivo_fuentes",
              "texto_citado", "resumen_version"]
MAX_CITADO = 300          # caracteres de cada fragmento citado en el CSV de ensayo


class Selector:
    """Recorre por lotes, por id, las convocatorias pendientes y listas de una
    pasada (`modo`: 'nuevas' u 'objetivo')."""

    def __init__(self, cur, desde, *, modo="nuevas", codigo=None, lote=LOTE):
        filtro = [PENDIENTE[modo]]
        if codigo:
            filtro.append("c.codigo_bdns = %(codigo)s")
        self.where = " AND ".join(filtro)
        self.params = dict(desde=desde, espera=resumen.ESPERA_DIAS, max_intentos=MAX_INTENTOS,
                           bloques=list(resumen.BLOQUES_ENTRADA), codigo=codigo, lote=lote)
        self.cur = cur

    def total(self) -> int:
        self.cur.execute(f"SELECT count(*) FROM convocatorias c WHERE {self.where}", self.params)
        return self.cur.fetchone()[0]

    def lote(self, ultimo) -> list:
        self.cur.execute(SQL_LOTE.format(where=self.where), dict(self.params, ultimo=ultimo))
        columnas = [d[0] for d in self.cur.description]
        filas = [dict(zip(columnas, f)) for f in self.cur.fetchall()]
        if not filas:
            return []
        self.cur.execute(SQL_FRAGMENTOS, dict(ids=[f["id"] for f in filas],
                                              bloques=list(resumen.BLOQUES_ENTRADA),
                                              max_fragmentos=MAX_FRAGMENTOS))
        fragmentos = {}
        for conv_id, id_, bloque, texto in self.cur.fetchall():
            fragmentos.setdefault(conv_id, []).append((id_, bloque, texto))
        for f in filas:
            f["fragmentos"] = fragmentos.get(f["id"], [])
        return filas


PARADA = (resumen.ServicioNoDisponible, resumen.AccesoDenegado)


def por_llm(filas, resumir, hilos=HILOS):
    """(salida, fallos, caido): salida [(fila, resumen.Resumen)]. `caido` es la
    excepción ServicioNoDisponible o AccesoDenegado si el servicio dejó de
    responder o rechazó la clave: no es fallo de la convocatoria y no se
    registra; lo ya resumido del lote se escribe igual."""

    def una(f):
        try:
            return f, resumir(f, f["fragmentos"]), None
        except Exception as e:                      # PARADA incluida
            return f, None, e

    salida, fallos, caido = [], [], None
    with ThreadPoolExecutor(hilos) as ex:
        for f, resultado, error in ex.map(una, filas):
            if isinstance(error, PARADA):
                if not isinstance(caido, resumen.AccesoDenegado):
                    caido = error
            elif error is not None:
                fallos.append((f, error))
            else:
                salida.append((f, resultado))
    return salida, fallos, caido


class Salida:
    """Destino de los resultados: la base (commit por lote) o un CSV (ensayo).
    `modo` es la pasada en curso: decide qué se escribe y la etapa de los errores."""

    def __init__(self, conn, ejecucion, modelo, csv_path=None):
        self.conn, self.ejecucion, self.modelo = conn, ejecucion, modelo
        self.modo = "nuevas"
        self.vistas = 0                                  # filas recibidas, de las dos pasadas
        self.guardadas, self.completados, self.errores = 0, 0, 0
        self.con_objetivo, self.de_bases, self.incompletos = 0, 0, 0
        self.tokens_entrada, self.tokens_salida, self.coste = 0, 0, 0.0
        self.version = resumen.version(modelo)
        self._csv = None
        if csv_path:
            self._fichero = open(csv_path, "w", encoding="utf-8", newline="")
            self._csv = csv.DictWriter(self._fichero, CAMPOS_CSV)
            self._csv.writeheader()

    def guardar(self, salida, fallos):
        nuevas = self.modo == "nuevas"
        self.vistas += len(salida) + len(fallos)
        incompletos = [(f, r) for f, r in salida if resumen.objetivo_incompleto(r, f["fragmentos"])]
        for _, r in salida:
            self.con_objetivo += bool(r.objetivo)
            self.de_bases += r.objetivo_origen == "bases"
            self.tokens_entrada += r.tokens_entrada
            self.tokens_salida += r.tokens_salida
            self.coste += r.coste
        if self._csv:
            for f, r in salida:
                textos = {i: t for i, _, t in f["fragmentos"]}
                fuentes = r.objetivo_fuentes or ()
                self._csv.writerow(dict(
                    modo=self.modo, id=f["id"], codigo_bdns=f["codigo_bdns"],
                    estado_vigencia=f["estado_vigencia"],
                    bloques=",".join(sorted({b for _, b, _ in f["fragmentos"]})),
                    descripcion=f["descripcion"],
                    titulo=r.titulo if nuevas else "", resumen=r.resumen if nuevas else "",
                    objetivo=r.objetivo or "", objetivo_origen=r.objetivo_origen or "",
                    objetivo_fuentes=",".join(map(str, fuentes)),
                    texto_citado=" | ".join(" ".join(str(textos[i]).split())[:MAX_CITADO]
                                            for i in fuentes),
                    resumen_version=self.version if nuevas else ""))
            if nuevas:
                self.guardadas += len(salida)
            else:
                self.completados += sum(r.objetivo is not None for _, r in salida)
        elif salida:
            with self.conn.cursor() as cur:
                if nuevas:
                    execute_values(cur, SQL_ACTUALIZAR,
                                   [(f["id"], r.titulo, r.resumen, self.version, r.objetivo,
                                     r.objetivo_fuentes, r.objetivo_origen) for f, r in salida],
                                   template=PLANTILLA, page_size=len(salida))
                    self.guardadas += cur.rowcount
                else:
                    execute_values(cur, SQL_OBJETIVO,
                                   [(f["id"], r.objetivo, r.objetivo_fuentes, r.objetivo_origen)
                                    for f, r in salida],
                                   template=PLANTILLA_OBJETIVO, page_size=len(salida))
                    self.completados += cur.rowcount
            self.conn.commit()
        contexto = {"modelo": self.modelo, "version": self.version, "pasada": self.modo}
        self.incompletos += len(incompletos)
        for f, r in incompletos:
            self._error("objetivo", f, ValueError(
                "sin objetivo" if r.objetivo is None
                else "el modelo no cita ningún fragmento de las bases para el objetivo"), contexto)
        for f, error in fallos:
            self.errores += 1
            self._error(ETAPA[self.modo], f, error, contexto)

    def _error(self, etapa, f, error, contexto):
        if self.ejecucion:
            self.ejecucion.registrar(etapa, error, codigo_bdns=f["codigo_bdns"],
                                     convocatoria_id=f["id"], contexto=contexto)
        else:
            print(f"  ✗ convocatoria {f['codigo_bdns']} ({etapa}): {type(error).__name__}: {error}",
                  file=sys.stderr, flush=True)

    def cerrar(self, csv_path=None):
        if self._csv:
            self._fichero.close()
            print(f"Ensayo: {csv_path} (nada escrito en la base)")


def _duracion(seg: float) -> str:
    seg = int(seg)
    return f"{seg // 3600} h {seg % 3600 // 60:02d} min" if seg >= 3600 else f"{seg // 60} min {seg % 60:02d} s"


def recorrer(selector, resumir_lote, salida, *, limite=None, que="convocatorias pendientes y listas"):
    """Procesa lotes hasta acabar o llegar a `limite`. Devuelve la excepción
    de PARADA si el servicio cayó o rechazó la clave (None si no)."""
    total = selector.total()
    if limite:
        total = min(total, limite)
    print(f"{total} {que}", flush=True)
    hechas, ultimo, n, t0 = 0, 0, 0, time.time()
    while hechas < total:
        filas = selector.lote(ultimo)[: total - hechas]
        if not filas:
            break
        res, fallos, caido = resumir_lote(filas)
        salida.guardar(res, fallos)
        hechas += len(filas)
        ultimo = filas[-1]["id"]
        n += 1
        cps = hechas / max(time.time() - t0, 1e-6)
        print(f"[{datetime.now():%H:%M:%S}] lote {n}: {hechas}/{total} "
              f"({100 * hechas / max(total, 1):.1f} %) · {cps:.2f} conv/s · "
              f"faltan {_duracion((total - hechas) / cps)} · resumidas {len(res)}"
              f" · errores {len(fallos)}", flush=True)
        if isinstance(caido, resumen.AccesoDenegado):
            print(f"[ERROR] OpenRouter rechaza la petición: {caido}. Revisa OPENROUTER_API_KEY "
                  f"y el crédito.", flush=True)
            return caido
        if caido:
            print(f"[AVISO] OpenRouter no responde: {caido}. Lo pendiente se recoge en la "
                  f"siguiente ejecución.", flush=True)
            return caido
    return None


def ejecutar(conn, ejecucion, args, config, resumir=resumen.resumir_llm) -> int:
    """0 si acaba o el servicio no responde; 1 si OpenRouter rechaza la clave."""
    salida = Salida(conn, ejecucion, config.modelo, args.ensayo)
    cur = conn.cursor()
    try:
        print(f"LLM: {config.modelo} en {config.base_url}, {args.hilos} a la vez, "
              f"versión {salida.version}, convocatorias desde {args.desde}", flush=True)
        lote = lambda filas: por_llm(filas, lambda f, fr: resumir(config, f, fr), args.hilos)
        caido, restante = None, args.limite
        # Primero el objetivo: así lo que se resume en esta ejecución no se repite enseguida.
        for modo, que in (("objetivo", "convocatorias resumidas con el objetivo por completar"),
                          ("nuevas", "convocatorias nuevas pendientes y listas")):
            salida.modo = modo
            sel = Selector(cur, args.desde, modo=modo, codigo=args.codigo, lote=args.lote)
            antes = salida.vistas
            caido = recorrer(sel, lote, salida, limite=restante, que=que)
            if caido:
                break
            if restante:
                restante -= salida.vistas - antes
                if restante <= 0:
                    break
        return 1 if isinstance(caido, resumen.AccesoDenegado) else 0
    finally:
        cur.close()
        print(f"Convocatorias resumidas: {salida.guardadas} · objetivos completados: "
              f"{salida.completados} · objetivo de las bases: {salida.de_bases}, "
              f"de BDNS: {salida.con_objetivo - salida.de_bases}, por completar: "
              f"{salida.incompletos} · con error: {salida.errores} · tokens "
              f"{salida.tokens_entrada} + {salida.tokens_salida} · coste {salida.coste:.4f} $")
        salida.cerrar(args.ensayo)


def _fecha(texto: str) -> date:
    try:
        return date.fromisoformat(texto)
    except ValueError:
        raise argparse.ArgumentTypeError(f"fecha no válida (AAAA-MM-DD): {texto!r}")


def _positivo(texto: str) -> int:
    n = int(texto)
    if n < 1:
        raise argparse.ArgumentTypeError("debe ser 1 o más")
    return n


def argumentos(argv=None):
    p = argparse.ArgumentParser(description="Título corto, resumen y objetivo de las convocatorias nuevas.")
    p.add_argument("--desde", type=_fecha, required=True, metavar="AAAA-MM-DD",
                   help="solo convocatorias que entraron en la base (created_at) desde esta fecha")
    p.add_argument("--limite", type=_positivo, help="máximo de convocatorias en esta ejecución")
    p.add_argument("--codigo", help="solo esta convocatoria (código BDNS), si está pendiente y lista")
    p.add_argument("--lote", type=_positivo, default=LOTE)
    p.add_argument("--hilos", type=_positivo, default=HILOS)
    p.add_argument("--ensayo", metavar="CSV", help="no escribe en la base: escribe este CSV")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = argumentos(argv)                         # antes de conectar: sin --desde no se toca nada
    try:
        config = resumen.cargar_config()
    except llm.ConfigInvalida as e:
        print(f"Error de configuración: {e}", file=sys.stderr)
        return 2
    conn = conectar_transaccional()
    if args.ensayo:
        conn.set_session(readonly=True)
        db, ejecucion = None, None
    else:
        db = conectar()
        ejecucion = Ejecucion(db, TAREA)
    try:
        codigo = ejecutar(conn, ejecucion, args, config)
        if ejecucion:
            ejecucion.resolver_resumenes()
            ejecucion.resolver_objetivos(resumen.BLOQUES_ENTRADA)
        return codigo
    finally:
        if ejecucion:
            print(ejecucion.resumen())
        conn.close()
        if db:
            db.close()


if __name__ == "__main__":
    sys.exit(main())
