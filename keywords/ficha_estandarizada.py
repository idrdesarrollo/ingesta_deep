"""Ficha estandarizada v2 de una convocatoria.

Esquema del prompt de extracción de la plataforma IDR para UNA convocatoria
(design.md D2 de estandarizacion-ficha-completa-v2), con las garantías de v1:
`cita` comprobada por regla, `confianza` por bloque, catálogo cerrado de
`campo`, códigos INE, tamaños de empresa y régimen de ayudas como enumerado.

- Modelos Pydantic: lo que el LLM debe devolver. Todos los campos son
  obligatorios (los opcionales son `X | None` sin defecto) y `extra='forbid'`,
  para que `esquema_estricto()` sirva como `response_format` estricto.
- Comprobación de citas y cálculo del `estado`.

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

SCHEMA_VERSION = "2.0"

Confianza = Literal["alta", "media", "baja"]
Importe = Annotated[float, Field(ge=0)]
# Descripción visible en el esquema estricto (que no lleva `format`): sin ella
# el modelo trata la fecha como texto libre y mete ahí la regla del plazo.
Fecha = Annotated[date, Field(description=(
    "Fecha ISO AAAA-MM-DD. Nunca texto: si depende de un hecho sin fecha "
    "conocida, null y la regla en el campo *_regla correspondiente."))]
Porcentaje = Annotated[float, Field(ge=0, le=100)]
Entero = Annotated[int, Field(ge=0)]
# CNAE-2025 (la que usa BDNS): sección (A-V) o división / grupo / clase (NN, NN.N, NN.NN).
CodigoCnae = Annotated[str, Field(pattern=r"^([A-V]|\d{2}(\.\d{1,2})?)$")]
CodigoIne = Annotated[str, Field(pattern=r"^\d{2}$")]
TipoBeneficiario = Literal[
    "autonomo", "microempresa", "pequena", "mediana", "gran_empresa", "otros"
]
CampoRegla = Literal[
    "forma_juridica", "tipo_entidad", "tamano_empresa", "plantilla",
    "volumen_negocio", "balance_general", "empresa_vinculada", "cnae",
    "epigrafe_iae", "ccaa", "provincia", "municipio", "sede_social_ccaa",
    "empadronamiento_municipio", "antiguedad_actividad_meses",
    "fecha_inicio_actividad", "alta_reta", "al_corriente_obligaciones",
    "empresa_en_crisis", "minimis_recibido_3_anios", "edad",
    "situacion_laboral", "nivel_estudios", "nota_media", "renta_familiar",
    "patrimonio", "otro",
]
Operador = Literal["==", "!=", "<", "<=", ">", ">=", "in", "not_in", "between", "exists"]
ValorRegla = bool | int | float | str | list[int | float | str] | None
EstadoFecha = Literal["abierta", "cerrada", "proxima", "indeterminada"]


class _Modelo(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OrganoConvocante(_Modelo):
    nombre: str
    tipo_administracion: Literal[
        "estatal", "comunidad_autonoma", "entidad_local", "universidad_publica",
        "organismo_autonomo", "fundacion_publica", "otro",
    ] | None
    nivel: Literal[
        "estatal", "autonomico", "local", "otros_organismos_publicos", "europeo"
    ] | None
    organo_gestor: str | None
    organo_resolutor: str | None
    cofinanciador: str | None
    firmante: str | None


class PublicacionOficial(_Modelo):
    diario: str | None
    numero: Entero | None
    disposicion: str | None
    fecha_publicacion: Fecha | None
    fecha_firma: Fecha | None
    fecha_efectos: Fecha | None


class Territorio(_Modelo):
    codigo_ine: CodigoIne
    nombre: str


class AmbitoGeografico(_Modelo):
    pais: Literal["ES"]
    ccaa: list[Territorio]
    provincias: list[Territorio]
    municipios: list[str]
    restriccion: str | None


class SectoresCnae(_Modelo):
    incluidos: list[CodigoCnae]
    excluidos: list[CodigoCnae]


class CriterioValoracion(_Modelo):
    criterio: str
    puntuacion_max: float | None


class ProcedimientoConcesion(_Modelo):
    tipo: Literal[
        "concurrencia_competitiva", "concurrencia_competitiva_no_concurso",
        "concesion_directa", "orden_de_llegada", "otro",
    ]
    descripcion: str | None
    organo_seleccion: str | None
    criterios_valoracion: list[CriterioValoracion]
    prorrateo: bool | None


class Ejercicio(_Modelo):
    anio: Entero
    importe: Importe
    tipo_credito: Literal["pago", "compromiso"] | None
    minimis: Importe | None
    no_minimis: Importe | None


class SubtopeGlobal(_Modelo):
    linea: str
    max_total: Importe
    nota: str | None


class Presupuesto(_Modelo):
    total: Importe | None
    aplicacion_presupuestaria: str | None
    ejercicios: list[Ejercicio]
    ampliable: bool | None
    subtopes_globales: list[SubtopeGlobal]


class TramoCuantia(_Modelo):
    condicion: str
    porcentaje: Porcentaje | None
    importe: Importe | None


class Cuantia(_Modelo):
    tipo_calculo: Literal[
        "importe_fijo", "porcentaje_gasto", "coste_real", "mixto", "otro"
    ] | None
    importe_minimo_por_beneficiario: Importe | None
    importe_maximo_por_beneficiario: Importe | None
    porcentaje_maximo: Porcentaje | None
    tramos: list[TramoCuantia]
    exclusiones: list[str]
    notas: str | None


class Linea(_Modelo):
    codigo: str
    descripcion: str
    porcentaje: Porcentaje | None
    tope_entidad: Importe | None
    condiciones_especiales: str | None
    minimis: bool | None


class CategoriaBeneficiario(_Modelo):
    tipo: str
    entidades: list[str]
    lineas_permitidas: list[str]
    lineas_excluidas: list[str]


class Beneficiarios(_Modelo):
    tipo_persona: Literal["fisica", "juridica", "ambas"] | None
    tipos: list[TipoBeneficiario]
    perfil: str | None
    categorias: list[CategoriaBeneficiario]
    excluidos: list[str]


class ValorPorMiembros(_Modelo):
    miembros: Annotated[int, Field(ge=1)]
    valor: float


class CriterioElegibilidad(_Modelo):
    id: Annotated[str, Field(pattern=r"^[EARPTSDF]\d+$")]
    campo: CampoRegla
    operador: Operador
    valor: ValorRegla
    valor_por_miembros: list[ValorPorMiembros]
    obligatorio: bool
    aplica_si: str | None
    excepcion: str | None
    fecha_referencia: Fecha | None
    nota: str | None
    cita: Annotated[str, Field(min_length=1)]


class UnidadFamiliar(_Modelo):
    aplica: bool
    miembros_computables: list[str]
    fecha_convivencia: Fecha | None
    calculo_renta: str | None
    no_computan: list[str]


class PeriodoElegibilidad(_Modelo):
    inicio: Fecha | None
    fin: Fecha | None


class Gastos(_Modelo):
    subvencionables: list[str]
    no_subvencionables: list[str]
    limites: list[str]
    periodo_elegibilidad: PeriodoElegibilidad


class Plazos(_Modelo):
    solicitud_inicio: Fecha | None
    solicitud_inicio_regla: str | None
    solicitud_fin: Fecha | None
    solicitud_fin_regla: str | None
    subsanacion_dias: Entero | None
    subsanacion_tipo_dias: Literal["habiles", "naturales"] | None
    alegaciones_dias: Entero | None
    resolucion_max: Fecha | None
    resolucion_max_regla: str | None
    silencio: Literal["desestimatorio", "estimatorio"] | None
    ejecucion_fin: Fecha | None
    justificacion_fin: Fecha | None
    justificacion_regla: str | None
    estado_a_fecha_analisis: EstadoFecha
    dias_restantes_a_fecha_analisis: int | None


class Presentacion(_Modelo):
    canal: list[Literal[
        "electronico_exclusivo", "presencial", "art_16_ley_39_2015", "registro_general"
    ]]
    url: str | None
    lugares: list[str]
    requiere_certificado_electronico: bool | None
    idiomas: list[str]
    solicitudes_por_persona: Entero | None


class Pago(_Modelo):
    modalidad: str | None
    anticipo: bool | None
    condiciones: str | None


class Compatibilidad(_Modelo):
    regimen: Literal["minimis", "exencion_rgec", "notificada", "no_ayuda_estado"] | None
    compatible_misma_finalidad: bool | None
    limite: str | None
    regimen_minimis: str | None


class Recurso(_Modelo):
    tipo: Literal["reposicion", "alzada", "contencioso"]
    plazo_meses: Entero
    organo: str | None
    contra: Literal["convocatoria", "resolucion"]


class ConfianzaBloques(_Modelo):
    organo_convocante: Confianza
    ambito_geografico: Confianza
    beneficiarios: Confianza
    criterios_elegibilidad: Confianza
    unidad_familiar: Confianza
    sectores_cnae: Confianza
    presupuesto: Confianza
    cuantia: Confianza
    plazos: Confianza
    procedimiento_concesion: Confianza
    compatibilidad: Confianza
    tramitacion: Confianza  # presentación, documentación, pago, justificación, recursos y publicidad


BLOQUES_CONFIANZA = tuple(ConfianzaBloques.model_fields)


class FichaEstandarizada(_Modelo):
    schema_version: Literal["2.0"]
    fecha_analisis: date
    moneda: Literal["EUR"]
    id_interno: str
    codigo_bdns: str | None
    titulo: str
    organo_convocante: OrganoConvocante
    publicacion_oficial: PublicacionOficial
    ambito_geografico: AmbitoGeografico
    tipo_ayuda: str | None
    instrumento: Literal[
        "subvencion_dineraria", "subvencion_dineraria_previa_justificacion",
        "subvencion_dineraria_pago_fraccionado", "prestamo", "garantia", "especie", "otro",
    ]
    sector: list[str]
    sectores_cnae: SectoresCnae
    finalidad: str | None
    procedimiento_concesion: ProcedimientoConcesion
    presupuesto: Presupuesto
    cuantia: Cuantia
    lineas: list[Linea]
    beneficiarios: Beneficiarios
    criterios_elegibilidad: list[CriterioElegibilidad]
    unidad_familiar: UnidadFamiliar
    gastos: Gastos
    plazos: Plazos
    presentacion: Presentacion
    documentacion: list[str]
    pago: Pago
    justificacion_requerida: list[str]
    compatibilidad: Compatibilidad
    obligaciones_post_concesion: list[str]
    incumplimientos_reintegro: list[str]
    fiscalidad: str | None
    recursos: list[Recurso]
    normativa: list[str]
    publicidad: list[str]
    tags_matching: list[str]
    alertas_calidad: list[str]
    confianza: ConfianzaBloques


def ficha_vacia(codigo_bdns: str | None, titulo: str, organo: str,
                fecha_analisis: date, confianza: str = "media") -> dict:
    """Ficha v2 válida con todos los bloques vacíos o nulos (base del modo
    simulado y de las pruebas)."""
    return {
        "schema_version": SCHEMA_VERSION, "fecha_analisis": fecha_analisis.isoformat(),
        "moneda": "EUR", "id_interno": f"BDNS-{codigo_bdns or 'SIN-CODIGO'}",
        "codigo_bdns": codigo_bdns, "titulo": titulo,
        "organo_convocante": {"nombre": organo, "tipo_administracion": None, "nivel": None,
                              "organo_gestor": None, "organo_resolutor": None,
                              "cofinanciador": None, "firmante": None},
        "publicacion_oficial": {"diario": None, "numero": None, "disposicion": None,
                                "fecha_publicacion": None, "fecha_firma": None,
                                "fecha_efectos": None},
        "ambito_geografico": {"pais": "ES", "ccaa": [], "provincias": [], "municipios": [],
                              "restriccion": None},
        "tipo_ayuda": None, "instrumento": "otro", "sector": [],
        "sectores_cnae": {"incluidos": [], "excluidos": []}, "finalidad": None,
        "procedimiento_concesion": {"tipo": "otro", "descripcion": None,
                                    "organo_seleccion": None, "criterios_valoracion": [],
                                    "prorrateo": None},
        "presupuesto": {"total": None, "aplicacion_presupuestaria": None, "ejercicios": [],
                        "ampliable": None, "subtopes_globales": []},
        "cuantia": {"tipo_calculo": None, "importe_minimo_por_beneficiario": None,
                    "importe_maximo_por_beneficiario": None, "porcentaje_maximo": None,
                    "tramos": [], "exclusiones": [], "notas": None},
        "lineas": [],
        "beneficiarios": {"tipo_persona": None, "tipos": [], "perfil": None,
                          "categorias": [], "excluidos": []},
        "criterios_elegibilidad": [],
        "unidad_familiar": {"aplica": False, "miembros_computables": [],
                            "fecha_convivencia": None, "calculo_renta": None,
                            "no_computan": []},
        "gastos": {"subvencionables": [], "no_subvencionables": [], "limites": [],
                   "periodo_elegibilidad": {"inicio": None, "fin": None}},
        "plazos": {"solicitud_inicio": None, "solicitud_inicio_regla": None,
                   "solicitud_fin": None, "solicitud_fin_regla": None,
                   "subsanacion_dias": None, "subsanacion_tipo_dias": None,
                   "alegaciones_dias": None, "resolucion_max": None,
                   "resolucion_max_regla": None, "silencio": None, "ejecucion_fin": None,
                   "justificacion_fin": None, "justificacion_regla": None,
                   "estado_a_fecha_analisis": "indeterminada",
                   "dias_restantes_a_fecha_analisis": None},
        "presentacion": {"canal": [], "url": None, "lugares": [],
                         "requiere_certificado_electronico": None, "idiomas": [],
                         "solicitudes_por_persona": None},
        "documentacion": [], "pago": {"modalidad": None, "anticipo": None, "condiciones": None},
        "justificacion_requerida": [],
        "compatibilidad": {"regimen": None, "compatible_misma_finalidad": None,
                           "limite": None, "regimen_minimis": None},
        "obligaciones_post_concesion": [], "incumplimientos_reintegro": [],
        "fiscalidad": None, "recursos": [], "normativa": [], "publicidad": [],
        "tags_matching": [], "alertas_calidad": [],
        "confianza": dict.fromkeys(BLOQUES_CONFIANZA, confianza),
    }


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
            elif k == "const":                # Literal de un solo valor
                limpio["enum"] = [v]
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
    for regla in datos.get("criterios_elegibilidad") or []:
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


def finalizar_ficha(ficha: dict, texto: str, alertas: list[str],
                    fecha_analisis: date | None = None) -> tuple[dict, str]:
    """Fija `fecha_analisis` (si se indica), marca `cita_verificada` en cada
    regla, añade alertas (las del preprocesado y las de citas) y devuelve
    (ficha, estado)."""
    ficha = copy.deepcopy(ficha)
    if fecha_analisis is not None:
        ficha["fecha_analisis"] = fecha_analisis.isoformat()
    for alerta in alertas:
        if alerta not in ficha["alertas_calidad"]:
            ficha["alertas_calidad"].append(alerta)
    for regla in ficha["criterios_elegibilidad"]:
        regla["cita_verificada"] = cita_verificada(regla["cita"], texto)
        if not regla["cita_verificada"]:
            ficha["alertas_calidad"].append(f"Cita no verificada en la regla {regla['id']}")
            ficha["confianza"]["criterios_elegibilidad"] = "baja"
    return ficha, calcular_estado(ficha)


# Bloques que decide el matching: solo su confianza baja manda a revisión.
BLOQUES_CLAVE = ("beneficiarios", "criterios_elegibilidad", "ambito_geografico", "plazos")


def calcular_estado(ficha: dict) -> str:
    """'revision' si hay citas no verificadas o confianza baja en un bloque clave."""
    if any(r.get("cita_verificada") is False for r in ficha["criterios_elegibilidad"]):
        return "revision"
    if any(ficha["confianza"][b] == "baja" for b in BLOQUES_CLAVE):
        return "revision"
    return "ok"
