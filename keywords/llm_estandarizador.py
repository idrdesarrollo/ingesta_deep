"""Cliente LLM remoto del robot (OpenRouter): estandarización y resumen.

- `cargar_config()`: configuración desde variables de entorno (+ `.env`).
  La comparten la estandarización y keywords/resumen.py (mismo LLM_MODELO).
- `peticion()`: UNA petición a OpenRouter (API compatible con OpenAI) con
  `response_format` json_schema estricto. Devuelve el contenido y el consumo;
  lanza `ErrorHTTP` o las excepciones de `requests`. Cada llamador decide sus
  reintentos y qué es un fallo.
- `decision()`: UNA petición a la Decisions API de OpenRouter (modelos de
  decisión como typesafe/jev-1.13; keywords/procedimientos.py). Devuelve las
  respuestas tipadas y el consumo, con la misma regla de errores que
  `peticion()`.
- `construir_mensajes()`: prompt versionado (`prompts/estandarizacion_vN.md`)
  con los hechos BDNS y el documento en bloques separados.
- `estandarizar()`: `peticion()` con validación Pydantic y un reintento;
  o el modo simulado (`LLM_PROVEEDOR=simulado`), determinista, sin red ni coste.

La clave nunca se registra ni aparece en los mensajes de error.
"""

import json
import os
import re
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Mapping

import requests
from dotenv import dotenv_values
from pydantic import ValidationError

from keywords.ficha_estandarizada import esquema_estricto, ficha_vacia, validar_ficha

RAIZ = Path(__file__).resolve().parent.parent
VERSION_PROMPT = "estandarizacion_v2"
TIMEOUT_S = 120
# Decisions API: otra ruta y otra versión que la de chat (LLM_BASE_URL, /api/v1).
URL_DECISIONES = "https://openrouter.ai/api/alpha/decisions"
INTENTOS = 2

PROVEEDORES = ("openrouter", "simulado")
MIN_CARACTERES, MAX_CARACTERES = 10_000, 1_000_000
NIVELES_SCORING = ("azul", "oportunidad", "revisar", "descartar")
NIVELES_DEFECTO = ("azul", "oportunidad")


class ConfigInvalida(ValueError):
    pass


class ErrorHTTP(RuntimeError):
    """Respuesta HTTP >= 400 de OpenRouter (`status`), sin la clave en el texto."""

    def __init__(self, status: int, texto: str):
        super().__init__(f"HTTP {status}: {texto}")
        self.status = status


@dataclass(frozen=True)
class Config:
    proveedor: str
    api_key: str
    base_url: str
    modelo: str
    max_caracteres: int
    niveles: tuple[str, ...] = NIVELES_DEFECTO

    def __repr__(self):  # nunca imprimir la clave
        return (f"Config(proveedor={self.proveedor!r}, base_url={self.base_url!r}, "
                f"modelo={self.modelo!r}, max_caracteres={self.max_caracteres}, "
                f"niveles={self.niveles})")


def entorno_con_dotenv(ruta_env: Path | None = None,
                       environ: Mapping[str, str] | None = None) -> dict:
    """Variables del `.env` (si existe) con las del entorno por encima."""
    ruta_env = ruta_env or RAIZ / ".env"
    environ = os.environ if environ is None else environ
    base = {k: v for k, v in dotenv_values(ruta_env).items() if v is not None} \
        if ruta_env.exists() else {}
    return {**base, **environ}


def cargar_config(environ: Mapping[str, str]) -> Config:
    """Valida la configuración; el error nombra la variable."""
    proveedor = (environ.get("LLM_PROVEEDOR") or "openrouter").strip()
    if proveedor not in PROVEEDORES:
        raise ConfigInvalida(f"LLM_PROVEEDOR debe ser uno de {PROVEEDORES}, no {proveedor!r}")
    api_key = (environ.get("OPENROUTER_API_KEY") or "").strip()
    if proveedor == "openrouter" and not api_key:
        raise ConfigInvalida("OPENROUTER_API_KEY es obligatoria con LLM_PROVEEDOR=openrouter")
    bruto = (environ.get("ESTANDARIZACION_MAX_CARACTERES") or "240000").strip()
    try:
        max_caracteres = int(bruto)
    except ValueError:
        max_caracteres = None
    if max_caracteres is None or not MIN_CARACTERES <= max_caracteres <= MAX_CARACTERES:
        raise ConfigInvalida(
            f"ESTANDARIZACION_MAX_CARACTERES debe ser un entero entre "
            f"{MIN_CARACTERES} y {MAX_CARACTERES}, no {bruto!r}"
        )
    bruto = environ.get("ESTANDARIZACION_NIVELES") or ",".join(NIVELES_DEFECTO)
    niveles = tuple(dict.fromkeys(n.strip().lower() for n in bruto.split(",") if n.strip()))
    if not niveles or not set(niveles) <= set(NIVELES_SCORING):
        raise ConfigInvalida(
            f"ESTANDARIZACION_NIVELES debe ser una lista separada por comas de "
            f"{NIVELES_SCORING}, no {bruto!r}"
        )
    return Config(
        proveedor=proveedor,
        api_key=api_key,
        base_url=(environ.get("LLM_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/"),
        modelo=(environ.get("LLM_MODELO") or "deepseek/deepseek-v4.1-flash").strip(),
        max_caracteres=max_caracteres,
        niveles=niveles,
    )


# ── Prompt ───────────────────────────────────────────────────────────────────

AVISO_SELECCION = (
    "AVISO: el texto de <documento> es una selección de fragmentos hecha por "
    "tamaño; puede faltar información. No deduzcas lo que no aparezca."
)
_ETIQUETA_DOCUMENTO_RE = re.compile(r"</?\s*documento\s*>", re.IGNORECASE)


def construir_mensajes(hechos: dict, texto: str, seleccionado: bool,
                       fecha_analisis: date) -> list[dict]:
    sistema = (RAIZ / "prompts" / f"{VERSION_PROMPT}.md").read_text(encoding="utf-8")
    partes = [
        f"<fecha_analisis>{fecha_analisis.isoformat()}</fecha_analisis>",
        "",
        "<hechos_bdns>",
        json.dumps(hechos, ensure_ascii=False, indent=2, default=str),
        "</hechos_bdns>",
        "",
    ]
    if seleccionado:
        partes += [AVISO_SELECCION, ""]
    partes += [
        "<documento>",
        _ETIQUETA_DOCUMENTO_RE.sub("[documento]", texto),
        "</documento>",
    ]
    return [
        {"role": "system", "content": sistema},
        {"role": "user", "content": "\n".join(partes)},
    ]


# ── Resultado ────────────────────────────────────────────────────────────────

@dataclass
class ResultadoLLM:
    ficha: dict | None
    error: str | None
    version_prompt: str
    modelo: str
    tokens_entrada: int = 0
    tokens_salida: int = 0
    coste: float = 0.0
    latencia_s: float = 0.0


def estandarizar(config: Config, hechos: dict, texto: str, seleccionado: bool,
                 fecha_analisis: date) -> ResultadoLLM:
    mensajes = construir_mensajes(hechos, texto, seleccionado, fecha_analisis)
    inicio = time.perf_counter()
    if config.proveedor == "simulado":
        resultado = _simulado(hechos, texto, fecha_analisis, mensajes)
    else:
        resultado = _openrouter(config, mensajes)
    resultado.latencia_s = round(time.perf_counter() - inicio, 3)
    return resultado


# ── OpenRouter ───────────────────────────────────────────────────────────────

def _sin_vallas(contenido: str) -> str:
    contenido = contenido.strip()
    if contenido.startswith("```"):
        contenido = re.sub(r"^```(?:json)?\s*|\s*```$", "", contenido)
    return contenido


def peticion(config: Config, mensajes: list[dict], nombre_esquema: str, esquema: dict,
             timeout: int = TIMEOUT_S) -> tuple[str, dict]:
    """(contenido sin vallas de código, `usage`) de una petición. ErrorHTTP si
    la respuesta es >= 400; ValueError si llega sin contenido; las excepciones
    de red de `requests` se propagan. Sin `max_tokens`: los modelos que razonan
    gastan el tope en el razonamiento y devuelven el contenido vacío."""
    cuerpo = {
        "model": config.modelo,
        "messages": mensajes,
        "temperature": 0,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": nombre_esquema, "strict": True, "schema": esquema},
        },
        "usage": {"include": True},
    }
    cabeceras = {"Authorization": f"Bearer {config.api_key}",
                 "Content-Type": "application/json"}
    resp = requests.post(f"{config.base_url}/chat/completions",
                         json=cuerpo, headers=cabeceras, timeout=timeout)
    if resp.status_code >= 400:
        raise _error_http(config, resp)
    datos = resp.json()
    eleccion = datos["choices"][0]
    contenido = eleccion["message"].get("content")
    if not contenido:
        raise ValueError(f"respuesta sin contenido (finish_reason={eleccion.get('finish_reason')!r})")
    return _sin_vallas(contenido), datos.get("usage") or {}


def _error_http(config: Config, resp) -> ErrorHTTP:
    texto = resp.text[:300]
    return ErrorHTTP(resp.status_code,
                     texto.replace(config.api_key, "***") if config.api_key else texto)


def decision(config: Config, modelo: str, state, preguntas: dict,
             timeout: int = TIMEOUT_S) -> tuple[dict, dict]:
    """RETIRADO (2026-12-14): solo la usaba keywords/procedimientos.py, que ya no se ejecuta.

    (`answers`, `usage`) de una petición a la Decisions API: `state` es lo
    que se evalúa (texto u objeto JSON) y `preguntas` el mapa clave →
    {type, instructions, criteria}. ErrorHTTP si la respuesta es >= 400;
    ValueError si llega sin `answers`; las excepciones de red de `requests` se
    propagan. Validar cada respuesta (refusal, tipo) es cosa del llamador."""
    cuerpo = {"model": modelo, "state": state, "questions": preguntas}
    cabeceras = {"Authorization": f"Bearer {config.api_key}",
                 "Content-Type": "application/json"}
    resp = requests.post(URL_DECISIONES, json=cuerpo, headers=cabeceras, timeout=timeout)
    if resp.status_code >= 400:
        raise _error_http(config, resp)
    datos = resp.json()
    answers = datos.get("answers")
    if not isinstance(answers, dict):
        raise ValueError("respuesta de decisión sin 'answers'")
    return answers, datos.get("usage") or {}


def _openrouter(config: Config, mensajes: list[dict]) -> ResultadoLLM:
    resultado = ResultadoLLM(None, None, VERSION_PROMPT, config.modelo)
    errores = []
    for intento in range(1, INTENTOS + 1):
        try:
            contenido, uso = peticion(config, mensajes, "ficha_estandarizada_v2",
                                      esquema_estricto())
            resultado.tokens_entrada += int(uso.get("prompt_tokens") or 0)
            resultado.tokens_salida += int(uso.get("completion_tokens") or 0)
            resultado.coste += float(uso.get("cost") or 0)
            resultado.ficha = validar_ficha(json.loads(contenido))
            resultado.error = None
            return resultado
        except ValidationError as e:
            errores.append(f"intento {intento}: respuesta no valida el esquema "
                           f"({e.error_count()} errores): {str(e)[:500]}")
        except Exception as e:  # red, HTTP, JSON o forma de respuesta
            mensaje = str(e).replace(config.api_key, "***") if config.api_key else str(e)
            errores.append(f"intento {intento}: {type(e).__name__}: {mensaje[:500]}")
    resultado.error = " | ".join(errores)
    return resultado


# ── Modo simulado ────────────────────────────────────────────────────────────

_llamadas_simuladas = 0

_PLANTILLA_RE = re.compile(r"m[aá]ximo\s+(?:de\s+)?(\d+)\s+(?:empleados|trabajadores)",
                           re.IGNORECASE)
_HASTA_EUROS_RE = re.compile(r"hasta\s+(?:un\s+m[aá]ximo\s+de\s+)?(\d{1,3}(?:\.\d{3})*"
                             r"(?:,\d+)?|\d+(?:,\d+)?)\s*(?:euros|€)", re.IGNORECASE)
_TIPOS_POR_CODIGO = {
    "2": ["otros"],
    "3": ["microempresa", "pequena", "mediana", "autonomo"],
    "4": ["gran_empresa"],
}


def llamadas_simuladas() -> int:
    return _llamadas_simuladas


def reiniciar_llamadas_simuladas() -> None:
    global _llamadas_simuladas
    _llamadas_simuladas = 0


def _nivel_organo(nivel1: str) -> str | None:
    n = (nivel1 or "").upper()
    if not n:
        return None
    if "ESTATAL" in n or "ESTADO" in n:
        return "estatal"
    if "AUTON" in n:
        return "autonomico"
    if "LOCAL" in n:
        return "local"
    return "otros_organismos_publicos"


_TIPO_ADMINISTRACION = {"estatal": "estatal", "autonomico": "comunidad_autonoma",
                        "local": "entidad_local"}


def _instrumento(instrumentos: list[dict]) -> str:
    for nombre in (i.get("nombre", "").upper() for i in instrumentos):
        for clave, valor in (("SUBVENCI", "subvencion_dineraria"), ("PRÉSTAMO", "prestamo"),
                             ("PRESTAMO", "prestamo"), ("GARANT", "garantia"),
                             ("ESPECIE", "especie")):
            if clave in nombre:
                return valor
    return "otro"


def _numero_es(texto: str) -> float:
    return float(texto.replace(".", "").replace(",", "."))


def _fecha(valor) -> date | None:
    return date.fromisoformat(valor) if valor else None


def estado_a_fecha(inicio: date | None, fin: date | None,
                   fecha_analisis: date) -> tuple[str, int | None]:
    """(estado_a_fecha_analisis, dias_restantes) a partir del plazo de solicitud."""
    if fin and fecha_analisis > fin:
        return "cerrada", None
    if inicio and fecha_analisis < inicio:
        return "proxima", None
    if inicio and fin:
        return "abierta", (fin - fecha_analisis).days
    return "indeterminada", None


def _simulado(hechos: dict, texto: str, fecha_analisis: date,
              mensajes: list[dict]) -> ResultadoLLM:
    global _llamadas_simuladas
    _llamadas_simuladas += 1

    organo = hechos.get("organo") or {}
    nivel = _nivel_organo(organo.get("nivel1"))
    ficha = ficha_vacia(
        str(hechos["codigo_bdns"]) if hechos.get("codigo_bdns") else None,
        hechos.get("descripcion") or "",
        organo.get("nivel3") or organo.get("nivel2") or organo.get("nivel1") or "",
        fecha_analisis,
    )
    ficha["organo_convocante"]["nivel"] = nivel
    ficha["organo_convocante"]["tipo_administracion"] = (
        _TIPO_ADMINISTRACION.get(nivel, "otro") if nivel else None)
    for b in hechos.get("beneficiarios") or []:
        for t in _TIPOS_POR_CODIGO.get(str(b.get("codigo")), []):
            if t not in ficha["beneficiarios"]["tipos"]:
                ficha["beneficiarios"]["tipos"].append(t)
    ficha["criterios_elegibilidad"] = [
        {"id": f"D{n}", "campo": "plantilla", "operador": "<=", "valor": int(m.group(1)),
         "valor_por_miembros": [], "obligatorio": True, "aplica_si": None,
         "excepcion": None, "fecha_referencia": None, "nota": None, "cita": m.group(0)}
        for n, m in enumerate(_PLANTILLA_RE.finditer(texto), start=1)
    ]
    hasta = _HASTA_EUROS_RE.search(texto)
    if hasta:
        ficha["cuantia"]["importe_maximo_por_beneficiario"] = _numero_es(hasta.group(1))
    ficha["finalidad"] = (hechos.get("finalidad") or {}).get("nombre")
    ficha["instrumento"] = _instrumento(hechos.get("instrumentos") or [])
    ficha["presupuesto"]["total"] = hechos.get("presupuesto_total")
    plazos = ficha["plazos"]
    plazos["solicitud_inicio"] = hechos.get("fecha_inicio_solicitud")
    plazos["solicitud_fin"] = hechos.get("fecha_fin_solicitud")
    estado, dias = estado_a_fecha(_fecha(plazos["solicitud_inicio"]),
                                  _fecha(plazos["solicitud_fin"]), fecha_analisis)
    plazos["estado_a_fecha_analisis"] = estado
    plazos["dias_restantes_a_fecha_analisis"] = dias

    ficha = validar_ficha(ficha)
    return ResultadoLLM(
        ficha=ficha, error=None, version_prompt=VERSION_PROMPT, modelo="simulado",
        tokens_entrada=sum(len(m["content"]) for m in mensajes) // 4,
        tokens_salida=len(json.dumps(ficha, ensure_ascii=False)) // 4,
        coste=0.0,
    )
