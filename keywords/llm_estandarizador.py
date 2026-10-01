"""Cliente LLM de la estandarización. Único código del robot que habla con un LLM.

- `cargar_config()`: configuración desde variables de entorno (+ `.env`).
- `construir_mensajes()`: prompt versionado (`prompts/estandarizacion_vN.md`)
  con los hechos BDNS y el documento en bloques separados.
- `estandarizar()`: OpenRouter (API compatible con OpenAI) con
  `response_format` json_schema estricto, validación Pydantic y un reintento;
  o el modo simulado (`LLM_PROVEEDOR=simulado`), determinista, sin red ni coste.

La clave nunca se registra ni aparece en los mensajes de error.
"""

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import requests
from dotenv import dotenv_values
from pydantic import ValidationError

from keywords.ficha_estandarizada import esquema_estricto, validar_ficha

RAIZ = Path(__file__).resolve().parent.parent
VERSION_PROMPT = "estandarizacion_v1"
TIMEOUT_S = 120
INTENTOS = 2

PROVEEDORES = ("openrouter", "simulado")
MIN_CARACTERES, MAX_CARACTERES = 10_000, 1_000_000


class ConfigInvalida(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    proveedor: str
    api_key: str
    base_url: str
    modelo: str
    max_caracteres: int

    def __repr__(self):  # nunca imprimir la clave
        return (f"Config(proveedor={self.proveedor!r}, base_url={self.base_url!r}, "
                f"modelo={self.modelo!r}, max_caracteres={self.max_caracteres})")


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
    return Config(
        proveedor=proveedor,
        api_key=api_key,
        base_url=(environ.get("LLM_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/"),
        modelo=(environ.get("LLM_MODELO") or "deepseek/deepseek-v4.1-flash").strip(),
        max_caracteres=max_caracteres,
    )


# ── Prompt ───────────────────────────────────────────────────────────────────

AVISO_SELECCION = (
    "AVISO: el texto de <documento> es una selección de fragmentos hecha por "
    "tamaño; puede faltar información. No deduzcas lo que no aparezca."
)
_ETIQUETA_DOCUMENTO_RE = re.compile(r"</?\s*documento\s*>", re.IGNORECASE)


def construir_mensajes(hechos: dict, texto: str, seleccionado: bool) -> list[dict]:
    sistema = (RAIZ / "prompts" / f"{VERSION_PROMPT}.md").read_text(encoding="utf-8")
    partes = [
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


def estandarizar(config: Config, hechos: dict, texto: str,
                 seleccionado: bool) -> ResultadoLLM:
    mensajes = construir_mensajes(hechos, texto, seleccionado)
    inicio = time.perf_counter()
    if config.proveedor == "simulado":
        resultado = _simulado(config, hechos, texto, mensajes)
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


def _openrouter(config: Config, mensajes: list[dict]) -> ResultadoLLM:
    resultado = ResultadoLLM(None, None, VERSION_PROMPT, config.modelo)
    cuerpo = {
        "model": config.modelo,
        "messages": mensajes,
        "temperature": 0,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "ficha_estandarizada_v1",
                "strict": True,
                "schema": esquema_estricto(),
            },
        },
        "usage": {"include": True},
    }
    cabeceras = {"Authorization": f"Bearer {config.api_key}",
                 "Content-Type": "application/json"}
    errores = []
    for intento in range(1, INTENTOS + 1):
        try:
            resp = requests.post(f"{config.base_url}/chat/completions",
                                 json=cuerpo, headers=cabeceras, timeout=TIMEOUT_S)
            if resp.status_code >= 400:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
            datos = resp.json()
            uso = datos.get("usage") or {}
            resultado.tokens_entrada += int(uso.get("prompt_tokens") or 0)
            resultado.tokens_salida += int(uso.get("completion_tokens") or 0)
            resultado.coste += float(uso.get("cost") or 0)
            contenido = datos["choices"][0]["message"]["content"]
            resultado.ficha = validar_ficha(json.loads(_sin_vallas(contenido)))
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


def _instrumento(instrumentos: list[dict]) -> str:
    for nombre in (i.get("nombre", "").upper() for i in instrumentos):
        for clave, valor in (("SUBVENCI", "subvencion"), ("PRÉSTAMO", "prestamo"),
                             ("PRESTAMO", "prestamo"), ("GARANT", "garantia"),
                             ("ESPECIE", "especie")):
            if clave in nombre:
                return valor
    return "otro"


def _numero_es(texto: str) -> float:
    return float(texto.replace(".", "").replace(",", "."))


def _simulado(config: Config, hechos: dict, texto: str,
              mensajes: list[dict]) -> ResultadoLLM:
    global _llamadas_simuladas
    _llamadas_simuladas += 1

    organo = hechos.get("organo") or {}
    tipos = []
    for b in hechos.get("beneficiarios") or []:
        for t in _TIPOS_POR_CODIGO.get(str(b.get("codigo")), []):
            if t not in tipos:
                tipos.append(t)
    reglas = [
        {"id": f"D{n}", "campo": "plantilla", "operador": "<=", "valor": int(m.group(1)),
         "obligatorio": True, "aplica_si": None, "excepcion": None, "nota": None,
         "cita": m.group(0)}
        for n, m in enumerate(_PLANTILLA_RE.finditer(texto), start=1)
    ]
    hasta = _HASTA_EUROS_RE.search(texto)
    finalidad = hechos.get("finalidad") or {}
    ficha = {
        "convocatoria": {"codigo_bdns": str(hechos.get("codigo_bdns") or ""),
                         "titulo": hechos.get("descripcion") or "", "linea": None},
        "organo": {"nombre": organo.get("nivel3") or organo.get("nivel2") or organo.get("nivel1"),
                   "nivel": _nivel_organo(organo.get("nivel1"))},
        "ambito": {"ccaa": [], "provincias": [], "municipios": [], "restriccion": None},
        "beneficiarios": {"tipos": tipos, "perfil": None, "excluidos": None},
        "elegibilidad": reglas,
        "sectores": {"cnae_incluidos": [], "cnae_excluidos": [], "descripcion": None},
        "finalidad": finalidad.get("nombre"),
        "instrumento": _instrumento(hechos.get("instrumentos") or []),
        "procedimiento": {"tipo": "otro", "criterios_valoracion": []},
        "cuantia": {
            "presupuesto_total": hechos.get("presupuesto_total"),
            "importe_minimo_por_beneficiario": None,
            "importe_maximo_por_beneficiario": _numero_es(hasta.group(1)) if hasta else None,
            "porcentaje_maximo": None,
            "tramos": [],
        },
        "gastos": {"subvencionables": [], "no_subvencionables": []},
        "plazos": {"solicitud_inicio": hechos.get("fecha_inicio_solicitud"),
                   "solicitud_inicio_regla": None,
                   "solicitud_fin": hechos.get("fecha_fin_solicitud"),
                   "solicitud_fin_regla": None,
                   "fin_ejecucion": None},
        "compatibilidad": {"regimen": None, "compatible_otras_ayudas": None, "limite": None},
        "tags_matching": [],
        "alertas_calidad": [],
        "confianza": dict.fromkeys(
            ["organo", "ambito", "beneficiarios", "elegibilidad", "sectores",
             "cuantia", "plazos", "procedimiento", "compatibilidad"], "media"),
    }
    ficha = validar_ficha(ficha)
    return ResultadoLLM(
        ficha=ficha, error=None, version_prompt=VERSION_PROMPT, modelo="simulado",
        tokens_entrada=sum(len(m["content"]) for m in mensajes) // 4,
        tokens_salida=len(json.dumps(ficha, ensure_ascii=False)) // 4,
        coste=0.0,
    )
