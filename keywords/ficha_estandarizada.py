"""Ficha estandarizada v1 de una convocatoria (núcleo de matching).

- Modelos Pydantic: lo que el LLM debe devolver. Todos los campos son
  obligatorios (los opcionales son `X | None` sin defecto) y `extra='forbid'`,
  para que `esquema_estricto()` sirva como `response_format` estricto.
- Comprobación de citas (design.md D8) y cálculo del `estado`.

`cita_verificada` NO forma parte del esquema que rellena el LLM: lo añade
`finalizar_ficha()` a cada regla del dict ya validado.
"""

import copy
import re
from collections import Counter
from datetime import date
from math import ceil
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from keywords.preprocesado_texto import quitar_tildes

SCHEMA_VERSION = "1.0"

Confianza = Literal["alta", "media", "baja"]
Importe = Annotated[float, Field(ge=0)]
Porcentaje = Annotated[float, Field(ge=0, le=100)]
CodigoCnae = Annotated[str, Field(pattern=r"^\d{2}(\.\d{1,2})?$")]
CodigoIne = Annotated[str, Field(pattern=r"^\d{2}$")]
TipoBeneficiario = Literal[
    "autonomo", "microempresa", "pequena", "mediana", "gran_empresa", "otros"
]
CampoRegla = Literal[
    "forma_juridica", "tamano_empresa", "plantilla", "volumen_negocio",
    "balance_general", "empresa_vinculada", "cnae", "epigrafe_iae", "ccaa",
    "provincia", "municipio", "antiguedad_actividad_meses",
    "fecha_inicio_actividad", "alta_reta", "al_corriente_obligaciones",
    "empresa_en_crisis", "minimis_recibido_3_anios", "otro",
]
Operador = Literal["==", "!=", "<", "<=", ">", ">=", "in", "not_in", "between", "exists"]
ValorRegla = bool | int | float | str | list[int | float | str] | None


class _Modelo(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Convocatoria(_Modelo):
    codigo_bdns: str
    titulo: str
    linea: str | None


class Organo(_Modelo):
    nombre: str | None
    nivel: Literal[
        "estatal", "autonomico", "local", "otros_organismos_publicos", "europeo"
    ] | None


class Territorio(_Modelo):
    codigo_ine: CodigoIne
    nombre: str


class Ambito(_Modelo):
    ccaa: list[Territorio]
    provincias: list[Territorio]
    municipios: list[str]
    restriccion: str | None


class Beneficiarios(_Modelo):
    tipos: list[TipoBeneficiario]
    perfil: str | None
    excluidos: str | None


class ReglaElegibilidad(_Modelo):
    id: Annotated[str, Field(pattern=r"^[ETSDF]\d+$")]
    campo: CampoRegla
    operador: Operador
    valor: ValorRegla
    obligatorio: bool
    aplica_si: str | None
    excepcion: str | None
    nota: str | None
    cita: Annotated[str, Field(min_length=1)]


class Sectores(_Modelo):
    cnae_incluidos: list[CodigoCnae]
    cnae_excluidos: list[CodigoCnae]
    descripcion: str | None


class CriterioValoracion(_Modelo):
    criterio: str
    puntuacion_maxima: float | None


class Procedimiento(_Modelo):
    tipo: Literal[
        "concurrencia_competitiva", "concesion_directa", "orden_de_llegada", "otro"
    ]
    criterios_valoracion: list[CriterioValoracion]


class Tramo(_Modelo):
    descripcion: str
    importe_maximo: Importe | None
    porcentaje_maximo: Porcentaje | None


class Cuantia(_Modelo):
    presupuesto_total: Importe | None
    importe_minimo_por_beneficiario: Importe | None
    importe_maximo_por_beneficiario: Importe | None
    porcentaje_maximo: Porcentaje | None
    tramos: list[Tramo]


class Gastos(_Modelo):
    subvencionables: list[str]
    no_subvencionables: list[str]


class Plazos(_Modelo):
    solicitud_inicio: date | None
    solicitud_inicio_regla: str | None
    solicitud_fin: date | None
    solicitud_fin_regla: str | None
    fin_ejecucion: date | None


class Compatibilidad(_Modelo):
    regimen: Literal["minimis", "exencion_rgec", "notificada", "no_ayuda_estado"] | None
    compatible_otras_ayudas: bool | None
    limite: str | None


class ConfianzaBloques(_Modelo):
    organo: Confianza
    ambito: Confianza
    beneficiarios: Confianza
    elegibilidad: Confianza
    sectores: Confianza
    cuantia: Confianza
    plazos: Confianza
    procedimiento: Confianza
    compatibilidad: Confianza


class FichaEstandarizada(_Modelo):
    convocatoria: Convocatoria
    organo: Organo
    ambito: Ambito
    beneficiarios: Beneficiarios
    elegibilidad: list[ReglaElegibilidad]
    sectores: Sectores
    finalidad: str | None
    instrumento: Literal["subvencion", "prestamo", "garantia", "especie", "otro"]
    procedimiento: Procedimiento
    cuantia: Cuantia
    gastos: Gastos
    plazos: Plazos
    compatibilidad: Compatibilidad
    tags_matching: list[str]
    alertas_calidad: list[str]
    confianza: ConfianzaBloques


# Palabras clave que no todos los proveedores aceptan en modo estricto.
# La validación real la hace Pydantic al recibir la respuesta.
_CLAVES_NO_ESTRICTAS = {"title", "default", "format", "pattern", "minimum",
                        "maximum", "minLength", "maxLength"}


def _limpiar_esquema(nodo):
    if isinstance(nodo, dict):
        limpio = {}
        for k, v in nodo.items():
            if k in ("properties", "$defs"):  # claves = nombres, no palabras clave
                limpio[k] = {nombre: _limpiar_esquema(s) for nombre, s in v.items()}
            elif k not in _CLAVES_NO_ESTRICTAS:
                limpio[k] = _limpiar_esquema(v)
        return limpio
    if isinstance(nodo, list):
        return [_limpiar_esquema(v) for v in nodo]
    return nodo


def esquema_estricto() -> dict:
    """JSON Schema de la ficha para `response_format` estricto."""
    return _limpiar_esquema(FichaEstandarizada.model_json_schema())


def validar_ficha(datos: dict) -> dict:
    """Valida un dict de ficha (con o sin `cita_verificada`) y lo devuelve
    normalizado a JSON (fechas como texto ISO)."""
    datos = copy.deepcopy(datos)
    for regla in datos.get("elegibilidad") or []:
        if isinstance(regla, dict):
            regla.pop("cita_verificada", None)
    return FichaEstandarizada.model_validate(datos).model_dump(mode="json")


# ── Citas ────────────────────────────────────────────────────────────────────

_UMBRAL_PALABRAS_CITA = 0.9


def _normalizar(texto: str) -> str:
    texto = " ".join(quitar_tildes(texto.lower()).split())
    return texto.rstrip(" .,;:")


def cita_verificada(cita: str, texto: str) -> bool:
    """La cita aparece literal (normalizada) o el 90 % de sus palabras aparece
    en una ventana contigua del texto del mismo número de palabras."""
    cita_n, texto_n = _normalizar(cita), _normalizar(texto)
    if not cita_n:
        return False
    if cita_n in texto_n:
        return True
    palabras_cita = re.findall(r"\w+", cita_n)
    palabras_texto = re.findall(r"\w+", texto_n)
    n = len(palabras_cita)
    if not n or len(palabras_texto) < n:
        return False
    objetivo, necesarias = Counter(palabras_cita), ceil(n * _UMBRAL_PALABRAS_CITA)
    ventana, aciertos = Counter(), 0
    for i, palabra in enumerate(palabras_texto):
        if ventana[palabra] < objetivo[palabra]:
            aciertos += 1
        ventana[palabra] += 1
        if i >= n:
            sale = palabras_texto[i - n]
            ventana[sale] -= 1
            if ventana[sale] < objetivo[sale]:
                aciertos -= 1
        if aciertos >= necesarias:
            return True
    return False


def finalizar_ficha(ficha: dict, texto: str, alertas: list[str]) -> tuple[dict, str]:
    """Marca `cita_verificada` en cada regla, añade alertas (las del
    preprocesado y las de citas) y devuelve (ficha, estado)."""
    ficha = copy.deepcopy(ficha)
    for alerta in alertas:
        if alerta not in ficha["alertas_calidad"]:
            ficha["alertas_calidad"].append(alerta)
    for regla in ficha["elegibilidad"]:
        regla["cita_verificada"] = cita_verificada(regla["cita"], texto)
        if not regla["cita_verificada"]:
            ficha["alertas_calidad"].append(f"Cita no verificada en la regla {regla['id']}")
            ficha["confianza"]["elegibilidad"] = "baja"
    return ficha, calcular_estado(ficha)


def calcular_estado(ficha: dict) -> str:
    """'revision' si hay citas no verificadas o algún bloque con confianza baja."""
    if any(r.get("cita_verificada") is False for r in ficha["elegibilidad"]):
        return "revision"
    if "baja" in ficha["confianza"].values():
        return "revision"
    return "ok"
