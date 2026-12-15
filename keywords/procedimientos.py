"""Sugerencia de procedimiento de la plataforma IDR para una convocatoria.

RETIRADO (2026-12-14): la plataforma IDR asigna el procedimiento al hacer el
matching. Este código se conserva sin borrar, pero ya no se ejecuta: su paso
de ejecutar_ingesta.bat está comentado. La tabla convocatoria_procedimiento
queda con la última sugerencia de cada convocatoria y no se actualiza.

Lo usa sugerirProcedimiento.py (migración 018: tabla convocatoria_procedimiento).
El modelo, la versión, las instrucciones, la consulta del catálogo y la huella
viven solo aquí.

Catálogo: los procedimientos del grupo 'subvenciones' no archivados de la base
de la plataforma (SQL_CATALOGO, leído con db.conectar_plataforma(), en solo
lectura), con sus fases. Los de 'fiscalidad' no se ofrecen: sus expedientes no
tienen convocatoria. Cada procedimiento es una opción de la pregunta `choice`
(criterios()), con su id de la plataforma como clave: el detalle lo pone la
plataforma, no este código.

Entrada (estado()): los metadatos de BDNS formateados como en el resumen
(resumen.datos_bdns(), sin el estado de vigencia), el título, el resumen y el
objetivo generados si existen, y los fragmentos de las bases que vería el
resumen (resumen.seleccion()).

Modelo: typesafe/jev-1.13 por la Decisions API de OpenRouter
(llm_estandarizador.decision(), OPENROUTER_API_KEY). Devuelve la probabilidad
de cada opción (suman 1: encaje relativo); validar() la comprueba. La
`confidence` de Jev no se usa: la confianza es la probabilidad del elegido.

Huella (huella()): sha256 de todo lo que ve el modelo. Si cambia la
convocatoria, el catálogo, las instrucciones, el modelo o VERSION, la tarea
vuelve a clasificar. Si cambian INSTRUCCIONES o estado(), sube VERSION.

Errores de sugerir() (los de OpenRouter, compartidos con el resumen):
- resumen.ServicioNoDisponible: red, 429 o 5xx tras los reintentos.
- resumen.AccesoDenegado: 401/402/403 (clave o crédito).
- Cualquier otra excepción (RespuestaNoValida incluida): fallo de esa convocatoria.
"""
import hashlib
import json
import re
import time
from collections import namedtuple

import requests

from keywords import llm_estandarizador as llm
from keywords import resumen
from keywords.resumen import AccesoDenegado, ServicioNoDisponible  # noqa: F401 (las reexporta)

MODELO = "typesafe/jev-1.13"
VERSION = "1"                       # súbela si cambian INSTRUCCIONES, criterios() o estado()
PREGUNTA = "procedimiento"
INTENTOS = 2
ESPERA_REINTENTO_S = 5
TOLERANCIA_SUMA = 0.01
TIMEOUT_S = 60

INSTRUCCIONES = (
    "Eres consultor de ayudas públicas españolas. ¿Con cuál de estos procedimientos de "
    "tramitación de la consultora se gestionaría el expediente de un cliente que pide esta "
    "convocatoria? Decide por el tipo de ayuda (subvención, préstamo, cheque…), el organismo "
    "convocante, el ámbito territorial y cómo se tramita y se justifica, comparándolos con la "
    "descripción y las fases de cada procedimiento. El procedimiento marcado como general por "
    "defecto es para las ayudas que no encajan en ninguno específico.")

SQL_CATALOGO = """
    SELECT p.id::text AS id, p.nombre, p.descripcion, p.predeterminado,
           coalesce(json_agg(json_build_object('nombre', f.nombre,
                                               'duracion_dias', f.duracion_dias,
                                               'responsable', f.responsable)
                             ORDER BY f.orden) FILTER (WHERE f.id IS NOT NULL),
                    '[]'::json) AS fases
    FROM procedimiento p
    LEFT JOIN fase_procedimiento f ON f.procedimiento_id = p.id
    WHERE p.grupo = 'subvenciones' AND p.archivado_en IS NULL
    GROUP BY p.id
    ORDER BY p.nombre"""

# Datos de BDNS que no ven el modelo ni la huella: el estado de vigencia no
# cambia el procedimiento y haría reclasificar cada vez que una pasa de
# Pendiente a Abierta.
_FUERA_DE_LA_ENTRADA = ("Estado",)
_GENERADOS = (("titulo", "Título"), ("resumen", "Resumen"), ("objetivo", "Objetivo"))

Sugerencia = namedtuple("Sugerencia", "procedimiento_id confianza probabilidades tokens_entrada coste")


class RespuestaNoValida(ValueError):
    """La respuesta de Jev no trae una elección válida entre las opciones dadas."""


def cargar_config(environ=None) -> llm.Config:
    """OPENROUTER_API_KEY de la configuración de la estandarización.
    ConfigInvalida si falta, o con LLM_PROVEEDOR=simulado: una sugerencia
    falsa con huella válida no se rehace nunca."""
    config = llm.cargar_config(llm.entorno_con_dotenv(environ=environ))
    if config.proveedor != "openrouter":
        raise llm.ConfigInvalida(
            f"la sugerencia de procedimiento necesita LLM_PROVEEDOR=openrouter, no "
            f"{config.proveedor!r}: lo guardado no se rehace mientras no cambie la entrada")
    return config


def version() -> str:
    return f"{VERSION}-{MODELO}"


def _limpio(texto) -> str:
    return re.sub(r"\s+", " ", str(texto or "")).strip()


def _fase(f: dict) -> str:
    detalle = [f"{f['duracion_dias']} días" if f.get("duracion_dias") else "",
               _limpio(f.get("responsable"))]
    detalle = ", ".join(d for d in detalle if d)
    return f"{_limpio(f.get('nombre'))} ({detalle})" if detalle else _limpio(f.get("nombre"))


def criterios(catalogo) -> dict:
    """{id: texto de la opción}: nombre (con la marca del predeterminado),
    descripción y fases en orden. `catalogo`: filas de SQL_CATALOGO."""
    opciones = {}
    for p in catalogo:
        texto = _limpio(p["nombre"])
        if p["predeterminado"]:
            texto += " (procedimiento general por defecto)"
        descripcion = _limpio(p["descripcion"]).rstrip(".")
        if descripcion:
            texto += f". {descripcion}"
        fases = [_fase(f) for f in (p["fases"] or ())]
        if fases:
            texto += ". Fases: " + " → ".join(fases)
        opciones[str(p["id"])] = texto + "."
    return opciones


def estado(meta: dict, fragmentos=()) -> dict:
    """El `state` que evalúa Jev: datos de BDNS, lo generado por el resumen y
    el texto de las bases por bloque (solo las secciones con contenido)."""
    datos = {k: v for k, v in resumen.datos_bdns(meta).items() if k not in _FUERA_DE_LA_ENTRADA}
    state = {"Datos de BDNS": datos}
    generados = {etiqueta: _limpio(meta.get(clave)) for clave, etiqueta in _GENERADOS
                 if _limpio(meta.get(clave))}
    if generados:
        state["Resumen de la convocatoria"] = generados
    bases = {}
    for _, bloque, texto in resumen.seleccion(fragmentos):
        bases.setdefault(bloque, []).append(texto)
    if bases:
        state["Texto de las bases"] = bases
    return state


def preguntas(opciones: dict) -> dict:
    return {PREGUNTA: {"type": "choice", "instructions": INSTRUCCIONES, "criteria": opciones}}


def huella(state: dict, opciones: dict) -> str:
    """sha256 de todo lo que ve el modelo, con las claves ordenadas."""
    entrada = {"version": version(), "preguntas": preguntas(opciones), "state": state}
    return hashlib.sha256(json.dumps(entrada, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()


def _numero(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validar(answers, ids) -> tuple:
    """(procedimiento_id, confianza, probabilidades) de una respuesta válida:
    pregunta de tipo choice, elección entre `ids`, una probabilidad numérica
    en [0, 1] por cada id y ninguna más, que suman 1 ± TOLERANCIA_SUMA.
    RespuestaNoValida si no."""
    r = answers.get(PREGUNTA) if isinstance(answers, dict) else None
    if not isinstance(r, dict):
        raise RespuestaNoValida(f"la respuesta no trae la pregunta {PREGUNTA!r}")
    if r.get("type") != "choice":
        raise RespuestaNoValida(f"respuesta de tipo {r.get('type')!r}, no 'choice': {r!r}"[:500])
    probs = r.get("probabilities")
    ids = set(ids)
    if not isinstance(probs, dict) or set(probs) != ids:
        faltan = sorted(ids - set(probs or ()))
        sobran = sorted(set(probs or ()) - ids)
        raise RespuestaNoValida(f"probabilidades que no casan con las opciones "
                                f"(faltan {faltan}, sobran {sobran})")
    if not all(_numero(v) and 0 <= v <= 1 for v in probs.values()):
        raise RespuestaNoValida(f"probabilidad no numérica o fuera de [0, 1]: {probs!r}")
    suma = sum(probs.values())
    if abs(suma - 1) > TOLERANCIA_SUMA:
        raise RespuestaNoValida(f"las probabilidades suman {suma:.4f}, no 1")
    elegido = r.get("choice")
    if elegido not in ids:
        raise RespuestaNoValida(f"elección {elegido!r} fuera de las opciones")
    probabilidades = {k: round(float(v), 4) for k, v in probs.items()}
    return elegido, probabilidades[elegido], probabilidades


def sugerir(config: llm.Config, state: dict, opciones: dict,
            espera_s: float = ESPERA_REINTENTO_S) -> Sugerencia:
    """Sugerencia de una convocatoria, con hasta INTENTOS peticiones. Ver los
    errores en el docstring del módulo."""
    tokens, coste = 0, 0.0
    for intento in range(1, INTENTOS + 1):
        try:
            answers, uso = llm.decision(config, MODELO, state, preguntas(opciones), TIMEOUT_S)
            tokens += int(uso.get("input_tokens") or 0)
            coste += float(uso.get("cost") or 0)
            return Sugerencia(*validar(answers, opciones), tokens, coste)
        except llm.ErrorHTTP as e:
            if e.status in (401, 402, 403):
                raise AccesoDenegado(str(e)) from e
            transitorio = e.status == 429 or e.status >= 500
            if intento == INTENTOS:
                raise ServicioNoDisponible(str(e)) if transitorio else e
        except (requests.ConnectionError, requests.Timeout) as e:
            if intento == INTENTOS:
                raise ServicioNoDisponible(f"{type(e).__name__}: {e}") from e
        except (ValueError, KeyError, TypeError):   # forma de la respuesta (RespuestaNoValida incluida)
            if intento == INTENTOS:
                raise
        time.sleep(espera_s)
    raise AssertionError("inalcanzable")
