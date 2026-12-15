"""Orquestación de la estandarización de convocatorias (tarea manual).

Lee `convocatorias`, `organos`, `catalogo_items`, `documentos` y
`documento_chunks`; escribe SOLO en `convocatoria_estandarizacion`.

Las consultas son funciones pequeñas que reciben el objeto `db`
(`keywords.db.Database`, autocommit): cada convocatoria queda guardada al
terminarla. Las pruebas sustituyen `db` por un doble en memoria.

La ingesta diaria no importa este módulo (ver CLAUDE.md).
"""

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from keywords import preprocesado_texto as pre
from keywords.ficha_estandarizada import SCHEMA_VERSION, finalizar_ficha
from keywords.llm_estandarizador import NIVELES_DEFECTO, VERSION_PROMPT, ResultadoLLM

LIMITE_DEFECTO, LIMITE_MIN, LIMITE_MAX = 20, 1, 1000

# (hechos, texto, seleccionado, fecha_analisis) -> ResultadoLLM
FuncionLLM = Callable[[dict, str, bool, date], ResultadoLLM]


class OpcionesInvalidas(ValueError):
    pass


class TablaFaltante(RuntimeError):
    pass


# ── Opciones ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Opciones:
    modo: str                    # 'una' | 'pendientes'
    codigo_bdns: str | None = None
    limite: int = LIMITE_DEFECTO
    forzar: bool = False
    prueba: bool = False
    fecha_analisis: date = field(default_factory=date.today)


def _fecha_analisis(valor) -> date:
    if valor is None or valor == "":
        return date.today()
    if isinstance(valor, date):
        return valor
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(valor)):
        raise OpcionesInvalidas("La fecha de análisis debe tener formato AAAA-MM-DD")
    try:
        return date.fromisoformat(str(valor))
    except ValueError:
        raise OpcionesInvalidas(f"Fecha de análisis inválida: {valor}") from None


def validar_opciones(datos: dict) -> Opciones:
    """Valida las opciones antes de conectar a la base."""
    modo = datos.get("modo")
    if modo not in ("una", "pendientes"):
        raise OpcionesInvalidas("modo debe ser 'una' o 'pendientes'")
    codigo = str(datos.get("codigo_bdns") or "").strip() or None
    if modo == "una" and not codigo:
        raise OpcionesInvalidas("Con una convocatoria hay que indicar el código BDNS")
    limite = datos.get("limite")
    limite = LIMITE_DEFECTO if limite is None else limite
    if not isinstance(limite, int) or isinstance(limite, bool) \
            or not LIMITE_MIN <= limite <= LIMITE_MAX:
        raise OpcionesInvalidas(f"El límite debe estar entre {LIMITE_MIN} y {LIMITE_MAX}")
    return Opciones(modo=modo, codigo_bdns=codigo if modo == "una" else None,
                    limite=limite, forzar=bool(datos.get("forzar")),
                    prueba=bool(datos.get("prueba")),
                    fecha_analisis=_fecha_analisis(datos.get("fecha_analisis")))


# ── Consultas ────────────────────────────────────────────────────────────────

def comprobar_tablas(db) -> None:
    fila = db.query(
        "SELECT to_regclass('public.documento_chunks'), "
        "to_regclass('public.convocatoria_estandarizacion')"
    )[0]
    if fila[0] is None:
        raise TablaFaltante(
            "Falta la tabla documento_chunks. La genera el proceso de ingesta de "
            "documentos (fuera de este repositorio); este robot solo la lee."
        )
    if fila[1] is None:
        raise TablaFaltante(
            "Falta la tabla convocatoria_estandarizacion: aplica "
            "migrations/009_convocatoria_estandarizacion.sql (con pg_dump antes)."
        )


def universo(db, niveles=NIVELES_DEFECTO) -> list[tuple[int, str]]:
    """(id, codigo_bdns) de las abiertas para personas jurídicas sin
    actividad económica (código BDNS 2), PYME (3) o gran empresa (4) cuyo
    scoring vigente está en `niveles` (ESTANDARIZACION_NIVELES, por defecto
    'azul' y 'oportunidad'). Se filtra por el código del catálogo, no por su
    id SERIAL. Más recientes primero (fecha
    de recepción en BDNS), para que --limite gaste el presupuesto en las
    convocatorias nuevas."""
    filas = db.query(
        "SELECT c.id, c.codigo_bdns FROM convocatorias c "
        "WHERE c.estado_vigencia = 'Abierta' "
        "  AND EXISTS (SELECT 1 FROM catalogo_items ci "
        "              WHERE ci.id = ANY(c.beneficiarios_ids) "
        "                AND ci.tipo = 'beneficiario' AND ci.codigo IN ('2', '3', '4')) "
        "  AND EXISTS (SELECT 1 FROM scoring_results sr "
        "              WHERE sr.convocatoria_id = c.id AND sr.es_vigente "
        "                AND sr.nivel_asignado = ANY(%s)) "
        "ORDER BY c.fecha_recepcion DESC, c.id DESC",
        (list(niveles),),
    )
    return [(f[0], f[1]) for f in filas or []]


def buscar_por_codigo(db, codigo_bdns: str) -> tuple[int, str] | None:
    filas = db.query("SELECT id, codigo_bdns FROM convocatorias WHERE codigo_bdns = %s",
                     (codigo_bdns,))
    return (filas[0][0], filas[0][1]) if filas else None


def documentos(db, convocatoria_id: int) -> list[dict]:
    filas = db.query(
        "SELECT id, nombre, url FROM documentos WHERE convocatoria_id = %s ORDER BY id",
        (convocatoria_id,),
    )
    return [{"id": f[0], "nombre": f[1], "url": f[2]} for f in filas or []]


def chunks(db, convocatoria_id: int) -> dict[int, list[str]]:
    """Textos de los chunks por documento, en orden. Filtra por convocatoria_id
    (el índice de documento_chunks está en esa columna)."""
    filas = db.query(
        "SELECT documento_id, texto FROM documento_chunks "
        "WHERE convocatoria_id = %s ORDER BY documento_id, orden",
        (convocatoria_id,),
    )
    por_doc: dict[int, list[str]] = {}
    for documento_id, texto in filas or []:
        por_doc.setdefault(documento_id, []).append(texto or "")
    return por_doc


def hechos_bdns(db, convocatoria_id: int) -> dict:
    fila = db.query(
        "SELECT c.codigo_bdns, c.descripcion, o.nivel1, o.nivel2, o.nivel3, "
        "       c.presupuesto_total, c.fecha_inicio_solicitud, c.fecha_fin_solicitud, "
        "       c.text_inicio, c.text_fin, c.regiones_ids, c.sectores_ids, "
        "       c.beneficiarios_ids, c.instrumentos_ids, c.finalidad_id, c.reglamento_id "
        "FROM convocatorias c LEFT JOIN organos o ON o.id = c.organo_id "
        "WHERE c.id = %s",
        (convocatoria_id,),
    )[0]
    ids = [i for col in ("regiones_ids", "sectores_ids", "beneficiarios_ids",
                         "instrumentos_ids") for i in (fila[col] or [])]
    ids += [i for i in (fila["finalidad_id"], fila["reglamento_id"]) if i is not None]
    catalogo = {}
    if ids:
        for i, codigo, nombre in db.query(
            "SELECT id, codigo, nombre FROM catalogo_items WHERE id = ANY(%s)", (ids,)
        ) or []:
            catalogo[i] = {"codigo": codigo, "nombre": nombre}

    def lista(col):
        return [catalogo[i] for i in (fila[col] or []) if i in catalogo]

    def fecha(valor):
        return valor.isoformat() if valor else None

    return {
        "codigo_bdns": fila["codigo_bdns"],
        "descripcion": fila["descripcion"],
        "organo": {"nivel1": fila["nivel1"], "nivel2": fila["nivel2"],
                   "nivel3": fila["nivel3"]},
        "regiones": lista("regiones_ids"),
        "sectores": lista("sectores_ids"),
        "beneficiarios": lista("beneficiarios_ids"),
        "instrumentos": lista("instrumentos_ids"),
        "finalidad": catalogo.get(fila["finalidad_id"]),
        "reglamento": catalogo.get(fila["reglamento_id"]),
        "presupuesto_total": float(fila["presupuesto_total"])
        if fila["presupuesto_total"] is not None else None,
        "fecha_inicio_solicitud": fecha(fila["fecha_inicio_solicitud"]),
        "fecha_fin_solicitud": fecha(fila["fecha_fin_solicitud"]),
        "text_inicio": fila["text_inicio"],
        "text_fin": fila["text_fin"],
    }


def fila_actual(db, convocatoria_id: int) -> dict | None:
    filas = db.query(
        "SELECT hash_texto, schema_version, version_prompt, estado "
        "FROM convocatoria_estandarizacion WHERE convocatoria_id = %s",
        (convocatoria_id,),
    )
    if not filas:
        return None
    f = filas[0]
    return {"hash_texto": f[0], "schema_version": f[1], "version_prompt": f[2], "estado": f[3]}


def guardar(db, convocatoria_id: int, r: ResultadoLLM, ficha: dict, estado: str,
            hash_: str, prep: pre.TextoPreparado) -> None:
    db.query(
        "INSERT INTO convocatoria_estandarizacion ("
        "  convocatoria_id, datos, schema_version, version_prompt, modelo, hash_texto,"
        "  estado, error, documentos_usados, caracteres_enviados, tokens_entrada,"
        "  tokens_salida, coste) "
        "VALUES (%s, %s::jsonb, %s, %s, %s, %s, %s, NULL, %s::integer[], %s, %s, %s, %s) "
        "ON CONFLICT (convocatoria_id) DO UPDATE SET "
        "  datos = EXCLUDED.datos, schema_version = EXCLUDED.schema_version,"
        "  version_prompt = EXCLUDED.version_prompt, modelo = EXCLUDED.modelo,"
        "  hash_texto = EXCLUDED.hash_texto, estado = EXCLUDED.estado, error = NULL,"
        "  documentos_usados = EXCLUDED.documentos_usados,"
        "  caracteres_enviados = EXCLUDED.caracteres_enviados,"
        "  tokens_entrada = EXCLUDED.tokens_entrada, tokens_salida = EXCLUDED.tokens_salida,"
        "  coste = EXCLUDED.coste, updated_at = NOW()",
        (convocatoria_id, json.dumps(ficha, ensure_ascii=False), SCHEMA_VERSION,
         r.version_prompt, r.modelo, hash_, estado, prep.documentos_usados,
         len(prep.texto), r.tokens_entrada, r.tokens_salida, r.coste),
    )


def guardar_error(db, convocatoria_id: int, r: ResultadoLLM, hash_: str,
                  prep: pre.TextoPreparado) -> None:
    """Si la fila existe solo cambian estado, error y updated_at (se conserva
    la ficha anterior y su trazabilidad); si no, se inserta sin datos."""
    db.query(
        "INSERT INTO convocatoria_estandarizacion ("
        "  convocatoria_id, datos, schema_version, version_prompt, modelo, hash_texto,"
        "  estado, error, documentos_usados, caracteres_enviados, tokens_entrada,"
        "  tokens_salida, coste) "
        "VALUES (%s, NULL, %s, %s, %s, %s, 'error', %s, %s::integer[], %s, %s, %s, %s) "
        "ON CONFLICT (convocatoria_id) DO UPDATE SET "
        "  estado = 'error', error = EXCLUDED.error, updated_at = NOW()",
        (convocatoria_id, SCHEMA_VERSION, r.version_prompt, r.modelo, hash_, r.error,
         prep.documentos_usados, len(prep.texto), r.tokens_entrada, r.tokens_salida,
         r.coste),
    )


# ── Bucle ────────────────────────────────────────────────────────────────────

def es_pendiente(fila: dict | None, hash_: str) -> bool:
    return (
        fila is None
        or fila["estado"] == "error"
        or fila["hash_texto"] != hash_
        or fila["schema_version"] != SCHEMA_VERSION
        or fila["version_prompt"] != VERSION_PROMPT
    )


@dataclass
class Resumen:
    procesadas: int = 0
    ok: int = 0
    revision: int = 0
    error: int = 0
    sin_texto: int = 0
    saltadas: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    coste: float = 0.0
    errores: list[dict] = field(default_factory=list)


def preparar(db, convocatoria_id: int, tope: int) -> pre.TextoPreparado | None:
    """Texto de la convocatoria, o None si algún documento relevante no tiene
    chunks (o no hay ninguno): `sin_texto`."""
    relevantes = pre.documentos_relevantes(documentos(db, convocatoria_id))
    por_doc = chunks(db, convocatoria_id)
    if not relevantes or any(not por_doc.get(d["id"]) for d in relevantes):
        return None
    return pre.preparar_texto(
        [{**d, "chunks": por_doc[d["id"]]} for d in relevantes], tope
    )


def _escribir_prueba(dir_salida: Path, codigo_bdns: str, hechos: dict,
                     prep: pre.TextoPreparado, ficha: dict | None, estado: str,
                     r: ResultadoLLM, fecha_analisis: date) -> None:
    carpeta = dir_salida / str(codigo_bdns)
    carpeta.mkdir(parents=True, exist_ok=True)
    entrada = {"fecha_analisis": fecha_analisis.isoformat(), "hechos": hechos,
               "texto": prep.texto, "seleccionado": prep.seleccionado,
               "alertas": prep.alertas, "documentos_usados": prep.documentos_usados}
    (carpeta / "entrada.json").write_text(
        json.dumps(entrada, ensure_ascii=False, indent=2), encoding="utf-8")
    salida = ficha if ficha is not None else {"estado": estado, "error": r.error}
    (carpeta / "ficha.json").write_text(
        json.dumps(salida, ensure_ascii=False, indent=2), encoding="utf-8")


def ejecutar(db, opciones: Opciones, llm: FuncionLLM, tope: int,
             dir_salida: Path, niveles=NIVELES_DEFECTO, log=print) -> Resumen:
    """Procesa las convocatorias una a una. Solo falla por conexión o por
    tablas que faltan; los errores del LLM se cuentan en el resumen."""
    comprobar_tablas(db)
    if opciones.modo == "una":
        encontrada = buscar_por_codigo(db, opciones.codigo_bdns)
        if encontrada is None:
            raise OpcionesInvalidas(f"No existe la convocatoria {opciones.codigo_bdns}")
        candidatas = [encontrada]
    else:
        candidatas = universo(db, niveles)

    resumen = Resumen()
    for convocatoria_id, codigo_bdns in candidatas:
        if opciones.modo == "pendientes" and resumen.procesadas >= opciones.limite:
            break
        prep = preparar(db, convocatoria_id, tope)
        if prep is None:
            resumen.sin_texto += 1
            log(f"[estandarizacion] {codigo_bdns}: sin_texto")
            continue
        hechos = hechos_bdns(db, convocatoria_id)
        hash_ = pre.hash_texto(hechos, prep.texto)
        if not opciones.forzar and not es_pendiente(fila_actual(db, convocatoria_id), hash_):
            resumen.saltadas += 1
            if opciones.modo == "una":
                log(f"[estandarizacion] {codigo_bdns}: no está pendiente (usa --forzar)")
            continue

        r = llm(hechos, prep.texto, prep.seleccionado, opciones.fecha_analisis)
        resumen.procesadas += 1
        resumen.tokens_entrada += r.tokens_entrada
        resumen.tokens_salida += r.tokens_salida
        resumen.coste += r.coste
        if r.ficha is not None:
            ficha, estado = finalizar_ficha(r.ficha, prep.texto, prep.alertas,
                                            opciones.fecha_analisis)
        else:
            ficha, estado = None, "error"
            resumen.errores.append({"codigo_bdns": codigo_bdns, "error": r.error})
        setattr(resumen, estado, getattr(resumen, estado) + 1)
        log(f"[estandarizacion] {codigo_bdns}: {estado} "
            f"({len(prep.texto)} caracteres, {r.tokens_entrada}+{r.tokens_salida} tokens)")

        if opciones.prueba:
            _escribir_prueba(dir_salida, codigo_bdns, hechos, prep, ficha, estado, r,
                             opciones.fecha_analisis)
            continue
        # La llamada al LLM puede durar minutos con la conexión inactiva.
        db.asegurar_conexion()
        if ficha is not None:
            guardar(db, convocatoria_id, r, ficha, estado, hash_, prep)
        else:
            guardar_error(db, convocatoria_id, r, hash_, prep)

    resumen.coste = round(resumen.coste, 6)
    dir_salida.mkdir(parents=True, exist_ok=True)
    (dir_salida / "resumen.json").write_text(
        json.dumps(asdict(resumen), ensure_ascii=False, indent=2), encoding="utf-8")
    return resumen
