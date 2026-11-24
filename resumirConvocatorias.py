"""Título corto, resumen y objetivo de las convocatorias nuevas (migraciones 013, 015, 016 y 017).

Rellena convocatorias.titulo, resumen, resumen_version, resumen_huella,
objetivo y objetivo_origen, y la tabla objetivo_fuentes, con el LLM de la
estandarización (OpenRouter, LLM_MODELO; keywords/resumen.py) a partir de los
metadatos de BDNS y del comienzo de los fragmentos de los bloques objeto,
beneficiarios y cuantia. El objetivo siempre se pone: de las bases con los
fragmentos que cita (origen 'bases', sus ids en objetivo_fuentes) o, si no hay
bases o no lo dicen, de los datos de BDNS (origen 'bdns', sin fuentes).

Por ejecución, en este orden:
0. siembra (sin LLM, no con --ensayo): las resumidas sin resumen_huella (las de
   antes de la 017) reciben la huella de sus datos actuales.
1. cambios: resumidas cuya huella guardada ya no coincide con la de sus datos
   (cambió el presupuesto, la descripción, los plazos o los beneficiarios;
   resumen.SQL_HUELLA). Rehace título, resumen, objetivo y fuentes.
2. objetivo: ya resumidas sin objetivo, con objetivo 'bdns' que ahora tienen
   fragmentos (los documentos llegaron después) o con objetivo 'bases' que se
   quedó sin fuentes (se borraron sus documentos). Rehace SOLO el objetivo; el
   título y el resumen no se tocan. Un objetivo 'bdns' no se cambia por otro
   'bdns'.
3. nuevas: sin titulo; título, resumen y objetivo.
Un objetivo que sigue sin ser definitivo (resumen.objetivo_incompleto) se
registra como error 'objetivo' y se reintenta en las ejecuciones siguientes
hasta MAX_INTENTOS pendientes.

- Solo convocatorias nuevas: created_at >= --desde (obligatoria). Las
  anteriores no se tocan nunca.
- La huella guardada es la que se leyó con los datos que vio el modelo: si los
  datos vuelven a cambiar mientras tanto, la siguiente ejecución la rehace.
- Espera a los documentos: una convocatoria Abierta se resume cuando todos
  sus documentos tienen fragmentos (o un error 'documento') y ninguno de sus
  fragmentos está pendiente de bloque, o cuando han pasado
  resumen.ESPERA_DIAS desde que entró. Las que no están abiertas no esperan:
  la ingesta no procesa sus documentos. Vale igual para las tres pasadas.

--limite cuenta las tres pasadas juntas. Por lotes de --lote (50) por id, con
una transacción por lote (convocatorias y objetivo_fuentes juntas): si se corta,
la siguiente ejecución sigue con lo pendiente. Una línea de log por lote.

Configuración (OPENROUTER_API_KEY, LLM_MODELO... de .env) no válida, o
LLM_PROVEEDOR=simulado: código 2 sin conectar a la base. OpenRouter sin
responder (red, 429, 5xx): aviso y código 0, sin registrar nada; lo pendiente
se recoge en la siguiente ejecución. Clave rechazada o sin crédito (401, 402,
403): para con código 1. Un fallo de una convocatoria se registra en
errores_procesamiento (etapa 'resumen' en las pasadas de cambios y nuevas,
'objetivo' en la del objetivo) y se deja de intentar tras MAX_INTENTOS fallos
pendientes. Al final, tokens y coste de la ejecución.

--ensayo CSV: abre la base en solo lectura y escribe lo que haría en el CSV.
No escribe en la base, tampoco errores ni la siembra (pero llama al LLM: tiene
coste).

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


# Por pasada (modo): qué está pendiente. Todas exigen LISTA y el tope de errores.
PENDIENTE = {
    # resumen_huella NULL = sin sembrar (solo con --ensayo, que no siembra): no es un cambio.
    "cambios": f"""
    c.titulo IS NOT NULL
    AND c.created_at >= %(desde)s
    AND c.resumen_huella IS NOT NULL
    AND c.resumen_huella <> {resumen.SQL_HUELLA}
    AND {LISTA}
    AND {_sin_tope('resumen')}""",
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
                         WHERE dc.convocatoria_id = c.id AND dc.bloque = ANY(%(bloques)s)))
         OR (c.objetivo_origen = 'bases'
             AND NOT EXISTS (SELECT 1 FROM objetivo_fuentes f WHERE f.convocatoria_id = c.id)))
    AND {LISTA}
    AND {_sin_tope('objetivo')}""",
}
ETAPA = {"cambios": "resumen", "objetivo": "objetivo", "nuevas": "resumen"}
REHACE = ("cambios", "nuevas")          # pasadas que escriben título y resumen

_NOMBRES = "ARRAY(SELECT ci.nombre FROM catalogo_items ci WHERE ci.id = ANY(c.{col}) ORDER BY ci.nombre)"

SQL_LOTE = f"""
    SELECT c.id, c.codigo_bdns, c.descripcion, {resumen.SQL_HUELLA} AS huella,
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

# Las resumidas antes de la 017 reciben la huella de sus datos actuales (sin LLM).
SQL_SIEMBRA = f"""
    UPDATE convocatorias c SET resumen_huella = {resumen.SQL_HUELLA}
    WHERE c.titulo IS NOT NULL AND c.resumen_huella IS NULL"""

# Título, resumen y objetivo, con la huella leída (la de los datos que vio el modelo).
_SET_RESUMEN = """
    UPDATE convocatorias c
    SET titulo = v.titulo, resumen = v.resumen, resumen_version = v.version,
        objetivo = v.objetivo, objetivo_origen = v.origen, resumen_huella = v.huella
    FROM (VALUES %s) AS v(id, titulo, resumen, version, objetivo, origen, huella)
    WHERE c.id = v.id"""
SQL_ACTUALIZAR = {
    "nuevas": _SET_RESUMEN + " AND c.titulo IS NULL RETURNING c.id",          # nunca sobrescribe
    "cambios": _SET_RESUMEN + " AND c.titulo IS NOT NULL RETURNING c.id",
}
PLANTILLA = "(%s::bigint, %s::text, %s::text, %s::text, %s::text, %s::text, %s::text)"

# Solo el objetivo; nunca un 'bdns' por otro 'bdns'.
SQL_OBJETIVO = """
    UPDATE convocatorias c
    SET objetivo = v.objetivo, objetivo_origen = v.origen
    FROM (VALUES %s) AS v(id, objetivo, origen)
    WHERE c.id = v.id AND c.titulo IS NOT NULL AND v.objetivo IS NOT NULL
      AND (c.objetivo IS NULL
           OR (c.objetivo_origen = 'bdns' AND v.origen = 'bases')
           OR (c.objetivo_origen = 'bases'
               AND NOT EXISTS (SELECT 1 FROM objetivo_fuentes f WHERE f.convocatoria_id = c.id)))
    RETURNING c.id"""
PLANTILLA_OBJETIVO = "(%s::bigint, %s::text, %s::text)"

# Fuentes del objetivo (017): las de las convocatorias escritas se sustituyen.
# Un fragmento borrado entre la lectura y la escritura se salta (la FK lo
# rechazaría y se perdería el lote); si el objetivo se queda sin fuentes, la
# pasada del objetivo lo rehace.
SQL_BORRAR_FUENTES = "DELETE FROM objetivo_fuentes WHERE convocatoria_id = ANY(%s)"
SQL_FUENTES = """
    INSERT INTO objetivo_fuentes (convocatoria_id, chunk_id, orden)
    SELECT v.convocatoria_id, v.chunk_id, v.orden
    FROM (VALUES %s) AS v(convocatoria_id, chunk_id, orden)
    JOIN documento_chunks dc ON dc.id = v.chunk_id"""
PLANTILLA_FUENTES = "(%s::bigint, %s::bigint, %s::smallint)"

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
        self.vistas = 0                                  # filas recibidas, de las tres pasadas
        self.guardadas, self.rehechas, self.completados, self.errores = 0, 0, 0, 0
        self.con_objetivo, self.de_bases, self.incompletos = 0, 0, 0
        self.tokens_entrada, self.tokens_salida, self.coste = 0, 0, 0.0
        self.version = resumen.version(modelo)
        self._csv = None
        if csv_path:
            self._fichero = open(csv_path, "w", encoding="utf-8", newline="")
            self._csv = csv.DictWriter(self._fichero, CAMPOS_CSV)
            self._csv.writeheader()

    def guardar(self, salida, fallos):
        rehace = self.modo in REHACE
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
                    titulo=r.titulo if rehace else "", resumen=r.resumen if rehace else "",
                    objetivo=r.objetivo or "", objetivo_origen=r.objetivo_origen or "",
                    objetivo_fuentes=",".join(map(str, fuentes)),
                    texto_citado=" | ".join(" ".join(str(textos[i]).split())[:MAX_CITADO]
                                            for i in fuentes),
                    resumen_version=self.version if rehace else ""))
            self._contar(len(salida) if rehace
                         else sum(r.objetivo is not None for _, r in salida))
        elif salida:
            self._contar(len(self._escribir(salida)))
        contexto = {"modelo": self.modelo, "version": self.version, "pasada": self.modo}
        self.incompletos += len(incompletos)
        for f, r in incompletos:
            self._error("objetivo", f, ValueError(
                "sin objetivo" if r.objetivo is None
                else "el modelo no cita ningún fragmento de las bases para el objetivo"), contexto)
        for f, error in fallos:
            self.errores += 1
            self._error(ETAPA[self.modo], f, error, contexto)

    def _contar(self, n):
        if self.modo == "nuevas":
            self.guardadas += n
        elif self.modo == "cambios":
            self.rehechas += n
        else:
            self.completados += n

    def _escribir(self, salida) -> set:
        """Una transacción por lote: el UPDATE de convocatorias y la sustitución
        de las fuentes del objetivo de las que escribió. Si algo falla, no queda
        nada a medias (rollback) y la excepción sigue. Devuelve los ids escritos."""
        try:
            with self.conn.cursor() as cur:
                if self.modo in REHACE:
                    filas = [(f["id"], r.titulo, r.resumen, self.version, r.objetivo,
                              r.objetivo_origen, f.get("huella")) for f, r in salida]
                    sql, plantilla = SQL_ACTUALIZAR[self.modo], PLANTILLA
                else:
                    filas = [(f["id"], r.objetivo, r.objetivo_origen) for f, r in salida]
                    sql, plantilla = SQL_OBJETIVO, PLANTILLA_OBJETIVO
                escritas = {fila[0] for fila in execute_values(
                    cur, sql, filas, template=plantilla, page_size=len(filas), fetch=True) or ()}
                if escritas:
                    cur.execute(SQL_BORRAR_FUENTES, (sorted(escritas),))
                    fuentes = [(f["id"], chunk, n) for f, r in salida if f["id"] in escritas
                               for n, chunk in enumerate(r.objetivo_fuentes or (), 1)]
                    if fuentes:
                        execute_values(cur, SQL_FUENTES, fuentes, template=PLANTILLA_FUENTES,
                                       page_size=len(fuentes))
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return escritas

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
        if not args.ensayo:
            cur.execute(SQL_SIEMBRA)
            sembradas = cur.rowcount
            conn.commit()
            print(f"Huella de los datos clave sembrada en {sembradas} convocatorias ya resumidas",
                  flush=True)
        caido, restante = None, args.limite
        # Cambios y objetivo antes que las nuevas: así lo que se resume en esta
        # ejecución no se repite enseguida.
        for modo, que in (("cambios", "convocatorias resumidas con los datos clave cambiados"),
                          ("objetivo", "convocatorias resumidas con el objetivo por completar"),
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
        print(f"Convocatorias resumidas: {salida.guardadas} · rehechas por cambios: "
              f"{salida.rehechas} · objetivos completados: "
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
            ejecucion.resolver_resumenes(resumen.SQL_HUELLA)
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
