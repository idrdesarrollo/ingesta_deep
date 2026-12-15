"""Sugerencia de procedimiento de la plataforma IDR por convocatoria (migración 018).

RETIRADO (2026-12-14): la plataforma IDR asigna el procedimiento al hacer el
matching. Este código se conserva sin borrar, pero ya no se ejecuta: su paso
de ejecutar_ingesta.bat está comentado. La tabla convocatoria_procedimiento
queda con la última sugerencia de cada convocatoria y no se actualiza.

Para cada convocatoria no cerrada guarda en convocatoria_procedimiento la
probabilidad de cada procedimiento del catálogo de la plataforma (suman 1:
encaje relativo), el más probable y su confianza, con el modelo de decisión
typesafe/jev-1.13 de OpenRouter (keywords/procedimientos.py). La plataforma la
lee para sugerir el procedimiento, que hoy se fija a mano.

- Catálogo: se lee al empezar de la base de la plataforma (PLATAFORMA_DB_*, solo
  lectura): procedimientos de 'subvenciones' no archivados, con sus fases.
- Entrada: datos de BDNS, título/resumen/objetivo del resumen y fragmentos de
  las bases (los mismos que ve el resumen).
- Por ejecución, en este orden: 'nuevas' (no cerradas sin sugerencia) y
  'cambios' (no cerradas cuya huella de entrada ya no coincide con la guardada:
  cambió la convocatoria, su resumen, sus fragmentos o el catálogo). Las
  cerradas conservan su última sugerencia. --limite cuenta las dos pasadas.
- Por lotes de --lote (50) por id, con una transacción por lote.
- Tras MAX_INTENTOS errores 'procedimiento' pendientes, la convocatoria deja de
  enviarse. --codigo clasifica solo esa convocatoria, esté o no cerrada y
  aunque no haya cambiado.

Códigos de salida: 2 configuración no válida (OPENROUTER_API_KEY,
PLATAFORMA_DB_NAME o LLM_PROVEEDOR=simulado), sin tocar nada. 0 con aviso si
la base de la plataforma no responde, el catálogo tiene menos de 2
procedimientos u OpenRouter no responde (red, 429, 5xx): lo pendiente se
recoge en la siguiente ejecución. 1 si OpenRouter rechaza la clave o no hay
crédito, o si la consulta del catálogo falla por otra causa (permisos,
tablas). Un fallo de una convocatoria se registra en errores_procesamiento con
etapa 'procedimiento'.

--ensayo CSV: base de ingesta en solo lectura; escribe en el CSV lo que
guardaría (una columna por procedimiento) y no registra errores. Sí llama a
Jev (tiene coste, ~0,0001 $ por convocatoria).

Uso:
    python sugerirProcedimiento.py --ensayo sugerencias.csv --limite 30
    python sugerirProcedimiento.py --limite 2000
    python sugerirProcedimiento.py --codigo 941239
"""
import argparse
import csv
import json
import sys
import time
from datetime import datetime

import psycopg2
from psycopg2.extras import DictCursor, execute_values

from keywords import llm_estandarizador as llm
from keywords import procedimientos as pr
from keywords import resumen
from keywords.db import conectar, conectar_plataforma, conectar_transaccional
from keywords.registro_errores import Ejecucion
from resumirConvocatorias import MAX_FRAGMENTOS, SQL_FRAGMENTOS, por_llm

TAREA = "sugerirProcedimiento"
LOTE = 50
HILOS = 8                 # peticiones a la vez a OpenRouter
MAX_INTENTOS = 3          # errores 'procedimiento' pendientes tras los que se deja de enviar
MIN_PROCEDIMIENTOS = 2    # con menos no hay nada que elegir

_SIN_TOPE = """c.id NOT IN (SELECT e.convocatoria_id FROM errores_procesamiento e
                     WHERE e.etapa = 'procedimiento' AND e.estado = 'pendiente'
                       AND e.convocatoria_id IS NOT NULL
                     GROUP BY e.convocatoria_id HAVING count(*) >= %(max_intentos)s)"""
WHERE = {
    "nuevas": f"c.estado_vigencia <> 'Cerrada' AND p.convocatoria_id IS NULL AND {_SIN_TOPE}",
    "cambios": f"c.estado_vigencia <> 'Cerrada' AND p.convocatoria_id IS NOT NULL AND {_SIN_TOPE}",
    "codigo": "c.codigo_bdns = %(codigo)s",
}

_NOMBRES = "ARRAY(SELECT ci.nombre FROM catalogo_items ci WHERE ci.id = ANY(c.{col}) ORDER BY ci.nombre)"

SQL_LOTE = f"""
    SELECT c.id, c.codigo_bdns, c.descripcion,
           concat_ws(' > ', o.nivel1, o.nivel2, o.nivel3) AS organo,
           f.nombre AS finalidad, c.presupuesto_total, c.estado_vigencia,
           c.fecha_inicio_solicitud, c.fecha_fin_solicitud, c.fecha_inicio_origen, c.fecha_fin_origen,
           c.text_inicio, c.text_fin, c.abierto_indefinido,
           {_NOMBRES.format(col='beneficiarios_ids')} AS beneficiarios,
           {_NOMBRES.format(col='sectores_ids')} AS sectores,
           {_NOMBRES.format(col='regiones_ids')} AS regiones,
           {_NOMBRES.format(col='instrumentos_ids')} AS instrumentos,
           c.titulo, c.resumen, c.objetivo,
           p.huella AS huella_guardada
    FROM convocatorias c
    LEFT JOIN organos o ON o.id = c.organo_id
    LEFT JOIN catalogo_items f ON f.id = c.finalidad_id
    LEFT JOIN convocatoria_procedimiento p ON p.convocatoria_id = c.id
    WHERE {{where}} AND c.id > %(ultimo)s
    ORDER BY c.id LIMIT %(lote)s"""

SQL_GUARDAR = """
    INSERT INTO convocatoria_procedimiento
        (convocatoria_id, procedimiento_id, confianza, probabilidades, huella, version,
         tokens_entrada, coste)
    VALUES %s
    ON CONFLICT (convocatoria_id) DO UPDATE SET
        procedimiento_id = EXCLUDED.procedimiento_id,
        confianza        = EXCLUDED.confianza,
        probabilidades   = EXCLUDED.probabilidades,
        huella           = EXCLUDED.huella,
        version          = EXCLUDED.version,
        tokens_entrada   = EXCLUDED.tokens_entrada,
        coste            = EXCLUDED.coste,
        updated_at       = now()"""
PLANTILLA = "(%s::bigint, %s::uuid, %s, %s::jsonb, %s, %s, %s, %s)"


class CatalogoNoDisponible(RuntimeError):
    """La base de la plataforma no responde o el catálogo no da para elegir: aviso y código 0."""


def leer_catalogo(conectar_fn=conectar_plataforma) -> list:
    """Filas de procedimientos.SQL_CATALOGO como dicts. ValueError si falta la
    configuración; CatalogoNoDisponible si la base no responde o hay menos de
    MIN_PROCEDIMIENTOS; cualquier otro error de PostgreSQL (permisos, tablas) sigue."""
    try:
        db = conectar_fn()
    except psycopg2.OperationalError as e:
        raise CatalogoNoDisponible(f"la base de la plataforma no responde: {e}".strip()) from e
    try:
        filas = [dict(f) for f in db.query(pr.SQL_CATALOGO) or ()]
    finally:
        db.close()
    if len(filas) < MIN_PROCEDIMIENTOS:
        raise CatalogoNoDisponible(f"el catálogo tiene {len(filas)} procedimientos de "
                                   f"subvenciones: hacen falta al menos {MIN_PROCEDIMIENTOS}")
    return filas


class Salida:
    """Destino de los resultados: la base (commit por lote) o un CSV (ensayo)."""

    def __init__(self, conn, ejecucion, catalogo, csv_path=None):
        self.conn, self.ejecucion = conn, ejecucion
        self.nombres = {p["id"]: p["nombre"] for p in catalogo}
        self.modo = "nuevas"
        self.guardadas, self.rehechas, self.errores = 0, 0, 0
        self.tokens, self.coste = 0, 0.0
        self.version = pr.version()
        self._csv = None
        if csv_path:
            self._fichero = open(csv_path, "w", encoding="utf-8", newline="")
            self._csv = csv.DictWriter(
                self._fichero, ["modo", "id", "codigo_bdns", "estado_vigencia", "descripcion",
                                "procedimiento", "confianza", *self.nombres.values(),
                                "tokens_entrada", "coste"])
            self._csv.writeheader()

    def guardar(self, salida, fallos):
        for _, s in salida:
            self.tokens += s.tokens_entrada
            self.coste += s.coste
        if self._csv:
            for f, s in salida:
                self._csv.writerow({
                    "modo": self.modo, "id": f["id"], "codigo_bdns": f["codigo_bdns"],
                    "estado_vigencia": f["estado_vigencia"], "descripcion": f["descripcion"],
                    "procedimiento": self.nombres[s.procedimiento_id], "confianza": s.confianza,
                    **{self.nombres[i]: p for i, p in s.probabilidades.items()},
                    "tokens_entrada": s.tokens_entrada, "coste": f"{s.coste:.6f}"})
        elif salida:
            self._escribir(salida)
        if self.modo == "cambios":
            self.rehechas += len(salida)
        else:
            self.guardadas += len(salida)
        contexto = {"modelo": pr.MODELO, "version": self.version, "pasada": self.modo}
        for f, error in fallos:
            self.errores += 1
            if self.ejecucion:
                self.ejecucion.registrar("procedimiento", error, codigo_bdns=f["codigo_bdns"],
                                         convocatoria_id=f["id"], contexto=contexto)
            else:
                print(f"  ✗ convocatoria {f['codigo_bdns']}: {type(error).__name__}: {error}",
                      file=sys.stderr, flush=True)

    def _escribir(self, salida):
        """Una transacción por lote: si algo falla, rollback y la excepción sigue."""
        filas = [(f["id"], s.procedimiento_id, s.confianza,
                  json.dumps(s.probabilidades, sort_keys=True), f["huella"], self.version,
                  s.tokens_entrada, round(s.coste, 6)) for f, s in salida]
        try:
            with self.conn.cursor() as cur:
                execute_values(cur, SQL_GUARDAR, filas, template=PLANTILLA, page_size=len(filas))
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def cerrar(self, csv_path=None):
        if self._csv:
            self._fichero.close()
            print(f"Ensayo: {csv_path} (nada escrito en la base)")


def _lote(cur, modo, ultimo, args):
    cur.execute(SQL_LOTE.format(where=WHERE[modo]),
                {"ultimo": ultimo, "lote": args.lote, "max_intentos": MAX_INTENTOS,
                 "codigo": args.codigo})
    filas = [dict(f) for f in cur.fetchall()]
    if filas:
        cur.execute(SQL_FRAGMENTOS, {"ids": [f["id"] for f in filas],
                                     "bloques": list(resumen.BLOQUES_ENTRADA),
                                     "max_fragmentos": MAX_FRAGMENTOS})
        fragmentos = {}
        for conv, id_, bloque, texto in cur.fetchall():
            fragmentos.setdefault(conv, []).append((id_, bloque, texto))
        for f in filas:
            f["fragmentos"] = fragmentos.get(f["id"], [])
    return filas


def recorrer(cur, modo, args, opciones, enviar, salida, restante):
    """Una pasada. Devuelve (enviadas, excepción de parada o None)."""
    ultimo, n, revisadas, enviadas, t0 = 0, 0, 0, 0, time.time()
    while restante is None or enviadas < restante:
        filas = _lote(cur, modo, ultimo, args)
        if not filas:
            break
        ultimo = filas[-1]["id"]
        revisadas += len(filas)
        for f in filas:
            f["state"] = pr.estado(f, f["fragmentos"])
            f["huella"] = pr.huella(f["state"], opciones)
        pendientes = [f for f in filas if modo != "cambios" or f["huella"] != f["huella_guardada"]]
        if restante is not None:
            pendientes = pendientes[: restante - enviadas]
        if not pendientes:
            continue
        res, fallos, caido = enviar(pendientes)
        salida.guardar(res, fallos)
        enviadas += len(pendientes)
        n += 1
        print(f"[{datetime.now():%H:%M:%S}] {modo} · lote {n}: revisadas {revisadas} · "
              f"enviadas {enviadas} · guardadas {len(res)} · errores {len(fallos)} · "
              f"{enviadas / max(time.time() - t0, 1e-6):.2f} conv/s", flush=True)
        if isinstance(caido, pr.AccesoDenegado):
            print(f"[ERROR] OpenRouter rechaza la petición: {caido}. Revisa OPENROUTER_API_KEY "
                  f"y el crédito.", flush=True)
            return enviadas, caido
        if caido:
            print(f"[AVISO] OpenRouter no responde: {caido}. Lo pendiente se recoge en la "
                  f"siguiente ejecución.", flush=True)
            return enviadas, caido
    print(f"{modo}: {revisadas} revisadas, {enviadas} enviadas al modelo", flush=True)
    return enviadas, None


def ejecutar(conn, ejecucion, args, config, catalogo, sugerir=pr.sugerir) -> int:
    """0 si acaba o el servicio no responde; 1 si OpenRouter rechaza la clave."""
    opciones = pr.criterios(catalogo)
    salida = Salida(conn, ejecucion, catalogo, args.ensayo)
    cur = conn.cursor(cursor_factory=DictCursor)
    try:
        print(f"Modelo: {pr.MODELO}, versión {salida.version}, {len(opciones)} procedimientos: "
              f"{', '.join(p['nombre'] for p in catalogo)}; {args.hilos} a la vez", flush=True)
        enviar = lambda filas: por_llm(filas, lambda f, _: sugerir(config, f["state"], opciones),
                                       args.hilos)
        restante, caido = args.limite, None
        for modo in (("codigo",) if args.codigo else ("nuevas", "cambios")):
            salida.modo = modo
            enviadas, caido = recorrer(cur, modo, args, opciones, enviar, salida, restante)
            if caido:
                break
            if restante is not None:
                restante -= enviadas
                if restante <= 0:
                    break
        return 1 if isinstance(caido, pr.AccesoDenegado) else 0
    finally:
        cur.close()
        print(f"Sugerencias nuevas: {salida.guardadas} · rehechas: {salida.rehechas} · "
              f"con error: {salida.errores} · tokens {salida.tokens} · "
              f"coste {salida.coste:.4f} $")
        salida.cerrar(args.ensayo)


def _positivo(texto: str) -> int:
    n = int(texto)
    if n < 1:
        raise argparse.ArgumentTypeError("debe ser 1 o más")
    return n


def argumentos(argv=None):
    p = argparse.ArgumentParser(description="Porcentaje de encaje de cada convocatoria no cerrada "
                                            "con los procedimientos de la plataforma IDR.")
    p.add_argument("--limite", type=_positivo, help="máximo de convocatorias enviadas al modelo")
    p.add_argument("--codigo", help="solo esta convocatoria (código BDNS), aunque no haya cambiado")
    p.add_argument("--lote", type=_positivo, default=LOTE)
    p.add_argument("--hilos", type=_positivo, default=HILOS)
    p.add_argument("--ensayo", metavar="CSV", help="no escribe en la base: escribe este CSV")
    return p.parse_args(argv)


def main(argv=None, leer=leer_catalogo) -> int:
    args = argumentos(argv)
    try:
        config = pr.cargar_config()
        catalogo = leer()
    except (llm.ConfigInvalida, ValueError) as e:
        print(f"Error de configuración: {e}", file=sys.stderr)
        return 2
    except CatalogoNoDisponible as e:
        print(f"[AVISO] {e}. No se clasifica nada en esta ejecución.", flush=True)
        return 0
    except psycopg2.Error as e:
        print(f"[ERROR] No se pudo leer el catálogo de procedimientos de la plataforma: "
              f"{type(e).__name__}: {str(e).strip()}", flush=True)
        return 1
    conn = conectar_transaccional()
    if args.ensayo:
        conn.set_session(readonly=True)
        db, ejecucion = None, None
    else:
        db = conectar()
        ejecucion = Ejecucion(db, TAREA)
    try:
        codigo = ejecutar(conn, ejecucion, args, config, catalogo)
        if ejecucion:
            ejecucion.resolver_procedimientos()
        return codigo
    finally:
        if ejecucion:
            print(ejecucion.resumen())
        conn.close()
        if db:
            db.close()


if __name__ == "__main__":
    sys.exit(main())
