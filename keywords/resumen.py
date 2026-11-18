"""Título corto y resumen de una convocatoria con un LLM local (Ollama).

Lo usa resumirConvocatorias.py (migración 013: convocatorias.titulo, resumen y
resumen_version). El prompt, el esquema y la versión viven solo aquí.

Entrada: los metadatos de BDNS de la convocatoria (`meta`, un dict con las
claves de CAMPOS y de LISTAS) y el texto de sus fragmentos de los bloques
BLOQUES_ENTRADA (`fragmentos`, pares (bloque, texto) en orden de documento).
Sin fragmentos se resume solo con los metadatos.

Salida: (titulo, resumen) ya normalizados (normalizar()). El título y el
resumen se generan una sola vez: si cambia el prompt, sube VERSION_PROMPT para
que resumen_version distinga lo nuevo; lo ya guardado no se regenera.

La conexión con Ollama (OLLAMA_URL, OllamaNoDisponible, comprobar_ollama) es la
de keywords/bloques.py, para no tener dos comprobaciones del servidor.
"""
import json
import os
import re
from datetime import date
from decimal import Decimal

import requests

from keywords.bloques import MODELO_LLM as _MODELO_BLOQUES
from keywords.bloques import OLLAMA_URL, OllamaNoDisponible, comprobar_ollama

VERSION_PROMPT = "3"                 # súbela si cambian INSTRUCCIONES, entrada() o los topes
MODELO_LLM = os.environ.get("RESUMEN_MODELO", _MODELO_BLOQUES)
MAX_TITULO = 90                      # caracteres del título guardado
MAX_TEXTO_BLOQUE = 1500              # caracteres de cada bloque que ve el modelo
BLOQUES_ENTRADA = ("objeto", "beneficiarios", "cuantia")
ESPERA_DIAS = 2                      # días que una convocatoria abierta espera a sus documentos
# Palabras que no pueden cerrar un título recortado («…de turismo de naturaleza en»).
_SIN_CIERRE = {"a", "al", "con", "de", "del", "e", "el", "en", "entre", "la", "las", "los",
               "o", "para", "por", "sin", "sobre", "u", "y"}

ESQUEMA_LLM = {"type": "object",
               "properties": {"titulo": {"type": "string"}, "resumen": {"type": "string"}},
               "required": ["titulo", "resumen"], "additionalProperties": False}

# Siempre igual y al principio: el servidor reutiliza esa parte entre peticiones.
INSTRUCCIONES = """Redactas el título y el resumen con los que una convocatoria de subvenciones públicas españolas aparece en un listado. Los lee un consultor que decide en pocos segundos si le interesa.

Recibes los datos de BDNS de la convocatoria y, si los hay, fragmentos de sus bases sobre el objeto, los beneficiarios y la cuantía. Pueden estar en español, catalán, gallego o euskera.

Título:
- Como mucho 80 caracteres. Di qué se subvenciona y, si cabe, para quién o dónde. Ejemplo: Ayudas a la digitalización del pequeño comercio de Aragón
- No copies fórmulas administrativas: nada de "Extracto de", "Resolución de", "Orden de", "por la que se convocan", fechas de la norma ni números de expediente.

Resumen:
- De 2 a 3 frases, en lenguaje llano y bien concordadas (se subvencionan los proyectos..., pueden pedirla...).
- Qué se subvenciona, quién puede pedirlo y, si los datos lo dicen, la cuantía y el plazo de solicitud.
- No repitas el título como primera frase: empieza aportando algo más.

Reglas:
- Escribe siempre en español, aunque la convocatoria esté en otra lengua.
- Usa solo lo que aparece en los datos recibidos. Si no consta la cuantía, el plazo o los beneficiarios, no los menciones ni los supongas.
- El presupuesto total es el dinero de toda la convocatoria, no lo que recibe cada beneficiario: preséntalo como presupuesto total, nunca como "hasta X €" ni como cuantía máxima. La ayuda por beneficiario solo si la dice el texto de las bases.
- El tipo de beneficiario de BDNS es una categoría genérica. Si el texto de las bases dice quién puede pedir la ayuda, usa eso; si no, menciona la categoría de BDNS sin adornarla.
- Para el lugar, usa el municipio, la provincia o la comunidad tal como aparecen en el órgano convocante o en las regiones.
- Sin comillas, sin markdown y sin empezar por "Esta convocatoria tiene por objeto".
Responde solo con JSON: {"titulo": "...", "resumen": "..."}"""

# Metadatos de una línea, en este orden: (clave de meta, etiqueta).
CAMPOS = (("descripcion", "Título oficial"),
          ("organo", "Órgano convocante"),
          ("finalidad", "Finalidad"),
          ("presupuesto_total", "Presupuesto total de la convocatoria"),
          ("estado_vigencia", "Estado"))
# Metadatos que son listas de nombres de catálogo.
LISTAS = (("beneficiarios", "Tipo de beneficiario (categoría genérica de BDNS)"),
          ("sectores", "Sectores"),
          ("regiones", "Regiones"),
          ("instrumentos", "Instrumentos"))


def version(modelo: str = None) -> str:
    """resumen_version de lo que genera el LLM: prompt + modelo."""
    return f"resumen-{VERSION_PROMPT}-{modelo or MODELO_LLM}"


def comprobar(url: str = None) -> None:
    """OllamaNoDisponible si el servidor no responde o no tiene MODELO_LLM."""
    comprobar_ollama(modelo=MODELO_LLM, url=url)


def _limpio(texto) -> str:
    return re.sub(r"\s+", " ", str(texto or "")).strip()


def _valor(v) -> str:
    if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
        if not v:
            return ""
        miles = f"{v:,.2f}".replace(",", "#").replace(".", ",").replace("#", ".")
        return f"{miles.removesuffix(',00')} €"
    if isinstance(v, date):
        return v.strftime("%d/%m/%Y")
    return _limpio(v)


# BDNS pone el artículo de los topónimos al final: «OLLERIA, L'», «AYUNTAMIENTO DE
# CARBALLIÑO, O». El modelo lo copia tal cual («…en Olleria, L»).
_ARTICULO_FINAL = re.compile(r"^(.*\bDE |)(.+), (L'|EL|LA|LOS|LAS|ELS|ES|SES|SA|O|A|OS|AS)$",
                             re.IGNORECASE)


def _toponimo(segmento: str) -> str:
    m = _ARTICULO_FINAL.match(segmento.strip())
    if not m:
        return segmento.strip()
    prefijo, nombre, articulo = m.groups()
    return f"{prefijo}{articulo}{'' if articulo.endswith(chr(39)) else ' '}{nombre}"


def _organo(texto) -> str:
    """Órgano «nivel1 > nivel2 > nivel3» con los artículos en su sitio."""
    return " > ".join(_toponimo(s) for s in _limpio(texto).split(" > ") if s.strip())


def _extremo(meta, campo) -> str:
    """Fecha de inicio o fin del plazo tal como la dio BDNS. Una fecha
    `calculada` (o de origen desconocido) es una estimación de
    resolucion_fechas: el LLM la escribiría como exacta y el resumen no se
    regenera, así que en su lugar va el texto original del plazo."""
    fecha = meta.get(f"fecha_{campo}_solicitud")
    texto = _limpio(meta.get(f"text_{campo}"))
    if fecha is not None and (meta.get(f"fecha_{campo}_origen") in ("bdns", "texto") or not texto):
        return _valor(fecha)
    return texto


def _plazo(meta) -> str:
    if meta.get("abierto_indefinido"):
        return "abierto, sin fecha de fin"
    partes = []
    inicio = _extremo(meta, "inicio")
    fin = _extremo(meta, "fin")
    if inicio:
        partes.append(f"desde {inicio}")
    if fin:
        partes.append(f"hasta {fin}")
    return " ".join(partes)


def entrada(meta: dict, fragmentos=()) -> str:
    """Mensaje de usuario: metadatos no vacíos y el comienzo de cada bloque."""
    lineas = ["DATOS DE BDNS"]
    for clave, etiqueta in CAMPOS:
        valor = _organo(meta.get(clave)) if clave == "organo" else _valor(meta.get(clave))
        if valor:
            lineas.append(f"- {etiqueta}: {valor}")
    plazo = _plazo(meta)
    if plazo:
        lineas.append(f"- Plazo de solicitud: {plazo}")
    for clave, etiqueta in LISTAS:
        nombres = [_limpio(n) for n in (meta.get(clave) or ()) if _limpio(n)]
        if nombres:
            lineas.append(f"- {etiqueta}: {'; '.join(nombres)}")

    textos = {}
    for bloque, texto in fragmentos:
        if bloque in BLOQUES_ENTRADA:
            textos.setdefault(bloque, []).append(_limpio(texto))
    if not textos:
        lineas.append("\nNo hay texto de las bases: usa solo los datos de BDNS.")
    for bloque in BLOQUES_ENTRADA:
        if bloque in textos:
            lineas.append(f"\nTEXTO DE LAS BASES ({bloque})\n"
                          f"{' '.join(textos[bloque])[:MAX_TEXTO_BLOQUE]}")
    return "\n".join(lineas)


def normalizar(salida: dict) -> tuple:
    """(titulo, resumen) limpios; el título, a MAX_TITULO sin partir palabras.
    ValueError si alguno queda vacío."""
    titulo = _limpio(salida.get("titulo")).strip("\"'«»“” ").rstrip(".")
    resumen = _limpio(salida.get("resumen"))
    if len(titulo) > MAX_TITULO:
        corte = titulo[:MAX_TITULO + 1]
        palabras = corte.split(" ")[:-1] if " " in corte else [titulo[:MAX_TITULO]]
        while len(palabras) > 1 and palabras[-1].lower().strip(",;:") in _SIN_CIERRE:
            palabras.pop()
        titulo = " ".join(palabras).rstrip(" ,;:-–—(")
    if not titulo or not resumen:
        raise ValueError(f"el modelo devolvió un título o un resumen vacío: {salida!r}")
    return titulo, resumen


def mensajes_llm(meta, fragmentos=()) -> list:
    return [{"role": "system", "content": INSTRUCCIONES},
            {"role": "user", "content": entrada(meta, fragmentos)}]


def resumir_llm(meta, fragmentos=(), modelo: str = None, url: str = None, timeout: int = 180) -> tuple:
    """(titulo, resumen) de una convocatoria. OllamaNoDisponible si no hay
    conexión con el servidor; cualquier otra excepción es un fallo de esta
    convocatoria."""
    cuerpo = {"model": modelo or MODELO_LLM, "messages": mensajes_llm(meta, fragmentos),
              "stream": False, "format": ESQUEMA_LLM, "think": False, "keep_alive": "10m",
              "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 300}}
    try:
        r = requests.post(f"{url or OLLAMA_URL}/api/chat", json=cuerpo, timeout=timeout)
    except requests.ConnectionError as e:
        raise OllamaNoDisponible(str(e)) from e
    r.raise_for_status()
    return normalizar(json.loads(r.json()["message"]["content"]))
