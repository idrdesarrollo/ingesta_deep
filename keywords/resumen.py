"""Título corto, resumen y objetivo de una convocatoria con un LLM remoto.

Lo usa resumirConvocatorias.py (migración 013: convocatorias.titulo, resumen y
resumen_version; 015 y 016: objetivo y objetivo_origen; 017: resumen_huella y la
tabla objetivo_fuentes). El prompt, el esquema, la versión y la huella de los
datos clave (SQL_HUELLA) viven solo aquí.

Entrada: los metadatos de BDNS de la convocatoria (`meta`, un dict con las
claves de CAMPOS y de LISTAS) y sus fragmentos de los bloques BLOQUES_ENTRADA
(`fragmentos`, ternas (id de documento_chunks, bloque, texto) en orden de
documento). Los fragmentos que ve el modelo van numerados [F1], [F2]...
(seleccion()). Sin fragmentos se resume solo con los metadatos.

Salida: (titulo, resumen, objetivo, objetivo_fuentes, objetivo_origen) ya
normalizados (normalizar()). El objetivo sale de las bases cuando el modelo
cita algún fragmento dado (origen 'bases', objetivo_fuentes con sus ids); si
no, de los datos de BDNS (origen 'bdns', sin fuentes). Un objetivo 'bdns' con
fragmentos dados está incompleto (objetivo_incompleto()): la tarea lo vuelve
a intentar con las bases. El título y el resumen se rehacen solo si cambian los
datos clave de la convocatoria (SQL_HUELLA): si cambia el prompt, sube
VERSION_PROMPT para que resumen_version distinga lo nuevo; lo ya guardado no se
regenera por eso.

LLM: el de la estandarización (OpenRouter, LLM_MODELO, OPENROUTER_API_KEY;
keywords/llm_estandarizador.py: cargar_config() y peticion()). Ya no usa
Ollama local. Errores de resumir_llm():
- ServicioNoDisponible: red, 429 o 5xx tras los reintentos. La tarea para sin
  registrar nada; lo pendiente se recoge en la siguiente ejecución.
- AccesoDenegado: 401/402/403 (clave o crédito). La tarea para con código 1.
- Cualquier otra excepción: fallo de esa convocatoria.
"""
import json
import re
import time
from collections import namedtuple
from datetime import date
from decimal import Decimal

import requests

from keywords import llm_estandarizador as llm

VERSION_PROMPT = "6"                 # súbela si cambian INSTRUCCIONES, entrada() o los topes
INTENTOS = 2                         # peticiones por convocatoria (fallo transitorio o respuesta no válida)
ESPERA_REINTENTO_S = 5
MAX_TITULO = 90                      # caracteres del título guardado
MAX_TEXTO_BLOQUE = 4000              # caracteres de cada bloque que ve el modelo
MAX_OBJETIVO = 500                   # caracteres del objetivo guardado (el prompt pide 400)
BLOQUES_ENTRADA = ("objeto", "beneficiarios", "cuantia")
ESPERA_DIAS = 2                      # días que una convocatoria abierta espera a sus documentos

# Huella de los datos clave de una convocatoria (alias c de convocatorias): si
# cambia el presupuesto, la descripción, los plazos o los beneficiarios, el
# título, el resumen y el objetivo se rehacen (migración 017,
# convocatorias.resumen_huella). Una sola expresión, para leer y para comparar:
# no copiarla en otro sitio (dos huellas distintas para los mismos datos).
SQL_HUELLA = (
    "md5(concat_ws('|', COALESCE(c.presupuesto_total::text, ''), COALESCE(c.descripcion, ''),"
    " COALESCE(c.fecha_inicio_solicitud::text, ''), COALESCE(c.fecha_fin_solicitud::text, ''),"
    " COALESCE(c.text_inicio, ''), COALESCE(c.text_fin, ''),"
    " COALESCE(c.beneficiarios_ids::text, '')))")
# Palabras que no pueden cerrar un título recortado («…de turismo de naturaleza en»).
_SIN_CIERRE = {"a", "al", "con", "de", "del", "e", "el", "en", "entre", "la", "las", "los",
               "o", "para", "por", "sin", "sobre", "u", "y"}

ESQUEMA_LLM = {"type": "object",
               "properties": {"titulo": {"type": "string"}, "resumen": {"type": "string"},
                              "objetivo": {"type": "string"},
                              "objetivo_citas": {"type": "array", "items": {"type": "integer"}}},
               "required": ["titulo", "resumen", "objetivo", "objetivo_citas"],
               "additionalProperties": False}

# Siempre igual y al principio: el servidor reutiliza esa parte entre peticiones.
INSTRUCCIONES = """Redactas el título, el resumen y el objetivo con los que una convocatoria de subvenciones públicas españolas aparece en un listado. Los lee un consultor que decide en pocos segundos si le interesa.

Recibes los datos de BDNS de la convocatoria y, si los hay, fragmentos numerados de sus bases ([F1], [F2]...) sobre el objeto, los beneficiarios y la cuantía. Pueden estar en español, catalán, gallego o euskera.

Título:
- Como mucho 80 caracteres. Di qué se subvenciona y, si cabe, para quién o dónde. Ejemplo: Ayudas a la digitalización del pequeño comercio de Aragón
- No copies fórmulas administrativas: nada de "Extracto de", "Resolución de", "Orden de", "por la que se convocan", fechas de la norma ni números de expediente.
- Si el título oficial dice el sector o la actividad (por ejemplo "(Agricultura)"), manda sobre los sectores de BDNS.

Resumen:
- De 2 a 3 frases, en lenguaje llano y bien concordadas (se subvencionan los proyectos..., pueden pedirla...).
- Qué se subvenciona, quién puede pedirlo y, si los datos lo dicen, la cuantía y el plazo de solicitud.
- No repitas el título como primera frase: empieza aportando algo más.

Objetivo (siempre lo hay):
- La finalidad de la convocatoria: para qué son estas ayudas, qué se quiere conseguir. De 1 a 2 frases y como mucho 400 caracteres. No copies el resumen ni digas que se convocan ayudas ("Convocar subvenciones para..." no es una finalidad).
- Siempre en español: si el fragmento está en catalán, gallego o euskera, tradúcelo; no copies palabras de esas lenguas.
- Si las bases dicen la finalidad, sale de ese texto, y en objetivo_citas pon solo los números de los fragmentos donde está escrita: [F2] se cita como 2. Suele estar en un fragmento del objeto. No cites fragmentos que no la dicen (beneficiarios, anexos, encabezados, firmas).
- Si no hay texto de las bases o no dicen la finalidad, escríbela a partir del título oficial y la finalidad de BDNS, sin añadir nada que no digan, y deja objetivo_citas [].

Reglas:
- Escribe siempre en español, aunque la convocatoria esté en otra lengua.
- Usa solo lo que aparece en los datos recibidos. Si no consta la cuantía, el plazo o los beneficiarios, no los menciones ni los supongas.
- El presupuesto total es el dinero de toda la convocatoria, no lo que recibe cada beneficiario: preséntalo como presupuesto total, nunca como "hasta X €" ni como cuantía máxima. La ayuda por beneficiario solo si la dice el texto de las bases.
- El tipo de beneficiario de BDNS es una categoría genérica. Si el texto de las bases dice quién puede pedir la ayuda, usa eso; si no, menciona la categoría de BDNS sin adornarla.
- Para el lugar, usa el municipio, la provincia o la comunidad tal como aparecen en el órgano convocante o en las regiones, letra por letra.
- Sin comillas, sin markdown y sin empezar por "Esta convocatoria tiene por objeto".
Responde solo con JSON: {"titulo": "...", "resumen": "...", "objetivo": "...", "objetivo_citas": [1]}"""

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


Resumen = namedtuple("Resumen", "titulo resumen objetivo objetivo_fuentes objetivo_origen "
                                 "tokens_entrada tokens_salida coste")


class ServicioNoDisponible(RuntimeError):
    """OpenRouter no responde (red, 429, 5xx): se reintenta otro día."""


class AccesoDenegado(RuntimeError):
    """OpenRouter rechaza la clave o no hay crédito (401, 402, 403)."""


def cargar_config(environ=None) -> llm.Config:
    """La configuración de la estandarización (LLM_MODELO, OPENROUTER_API_KEY...).
    ConfigInvalida si falta algo o con LLM_PROVEEDOR=simulado: el resumen no
    se regenera nunca, así que un texto simulado se quedaría para siempre."""
    config = llm.cargar_config(llm.entorno_con_dotenv(environ=environ))
    if config.proveedor != "openrouter":
        raise llm.ConfigInvalida(
            f"el resumen necesita LLM_PROVEEDOR=openrouter, no {config.proveedor!r}: "
            f"guarda los textos una sola vez")
    return config


def version(modelo: str) -> str:
    """resumen_version de lo que genera el LLM: prompt + modelo."""
    return f"resumen-{VERSION_PROMPT}-{modelo}"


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


def seleccion(fragmentos=()) -> list:
    """Los fragmentos que ve el modelo, en orden de BLOQUES_ENTRADA y de
    documento, cada bloque hasta MAX_TEXTO_BLOQUE caracteres: [(id, bloque,
    texto recortado)]. El i-ésimo es el [F{i}] del prompt."""
    vistos = []
    for bloque in BLOQUES_ENTRADA:
        resto = MAX_TEXTO_BLOQUE
        for id_, b, texto in fragmentos:
            texto = _limpio(texto)
            if b != bloque or not texto or resto <= 0:
                continue
            vistos.append((id_, bloque, texto[:resto]))
            resto -= len(texto)
    return vistos


def datos_bdns(meta: dict) -> dict:
    """{etiqueta: valor} de los metadatos de BDNS no vacíos, ya formateados y
    en este orden: CAMPOS, plazo y LISTAS. Una fecha de plazo `calculada` va
    como su texto original (_extremo). La usan entrada() y la sugerencia de
    procedimiento (keywords/procedimientos.py), que ven así los mismos datos."""
    datos = {}
    for clave, etiqueta in CAMPOS:
        valor = _organo(meta.get(clave)) if clave == "organo" else _valor(meta.get(clave))
        if valor:
            datos[etiqueta] = valor
    plazo = _plazo(meta)
    if plazo:
        datos["Plazo de solicitud"] = plazo
    for clave, etiqueta in LISTAS:
        nombres = [_limpio(n) for n in (meta.get(clave) or ()) if _limpio(n)]
        if nombres:
            datos[etiqueta] = "; ".join(nombres)
    return datos


def entrada(meta: dict, fragmentos=()) -> str:
    """Mensaje de usuario: metadatos no vacíos y los fragmentos numerados."""
    lineas = ["DATOS DE BDNS"]
    lineas += [f"- {etiqueta}: {valor}" for etiqueta, valor in datos_bdns(meta).items()]

    vistos = seleccion(fragmentos)
    if not vistos:
        lineas.append("\nNo hay texto de las bases: usa solo los datos de BDNS; el objetivo, "
                      "a partir del título oficial y la finalidad, con objetivo_citas [].")
    actual = None
    for n, (_, bloque, texto) in enumerate(vistos, 1):
        if bloque != actual:
            lineas.append(f"\nTEXTO DE LAS BASES ({bloque})")
            actual = bloque
        lineas.append(f"[F{n}] {texto}")
    return "\n".join(lineas)


def _objetivo(salida: dict, ids) -> tuple:
    """(objetivo, fuentes, origen): con alguna cita a un fragmento dado
    (1..len(ids)), (texto, ids citados, 'bases'); sin cita válida, (texto,
    None, 'bdns'); sin texto, (None, None, None)."""
    texto = _limpio(salida.get("objetivo")).strip("\"'«»“” ")
    if not texto:
        return None, None, None
    citas = [c for c in salida.get("objetivo_citas") or ()
             if isinstance(c, int) and not isinstance(c, bool) and 1 <= c <= len(ids)]
    fuentes = list(dict.fromkeys(ids[c - 1] for c in citas))
    if len(texto) > MAX_OBJETIVO:
        corte = texto[:MAX_OBJETIVO]
        fin = corte.rfind(". ")
        texto = corte[:fin + 1] if fin > 0 else corte.rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    return (texto, fuentes, "bases") if fuentes else (texto, None, "bdns")


def objetivo_incompleto(r, fragmentos=()) -> bool:
    """El objetivo de `r` no es definitivo: falta, o es 'bdns' habiendo texto de
    las bases que el modelo pudo citar. La tarea registra un error 'objetivo' y
    lo vuelve a intentar (con tope)."""
    return r.objetivo is None or (r.objetivo_origen != "bases" and bool(seleccion(fragmentos)))


def normalizar(salida: dict, ids=()) -> tuple:
    """(titulo, resumen, objetivo, objetivo_fuentes, objetivo_origen) limpios; el título, a
    MAX_TITULO sin partir palabras. `ids`: los de seleccion(), en orden (la
    cita n es ids[n-1]). ValueError si el título o el resumen quedan vacíos."""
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
    return (titulo, resumen, *_objetivo(salida, list(ids)))


def mensajes_llm(meta, fragmentos=()) -> list:
    return [{"role": "system", "content": INSTRUCCIONES},
            {"role": "user", "content": entrada(meta, fragmentos)}]


def resumir_llm(config: llm.Config, meta, fragmentos=(), espera_s: float = ESPERA_REINTENTO_S) -> Resumen:
    """Resumen de una convocatoria (ver normalizar()), con hasta INTENTOS
    peticiones. ServicioNoDisponible / AccesoDenegado: ver el docstring del
    módulo; cualquier otra excepción es un fallo de esta convocatoria."""
    mensajes = mensajes_llm(meta, fragmentos)
    ids = [id_ for id_, _, _ in seleccion(fragmentos)]
    tokens_entrada = tokens_salida = 0
    coste = 0.0
    for intento in range(1, INTENTOS + 1):
        try:
            contenido, uso = llm.peticion(config, mensajes, "resumen_convocatoria", ESQUEMA_LLM)
            tokens_entrada += int(uso.get("prompt_tokens") or 0)
            tokens_salida += int(uso.get("completion_tokens") or 0)
            coste += float(uso.get("cost") or 0)
            return Resumen(*normalizar(json.loads(contenido), ids),
                           tokens_entrada, tokens_salida, coste)
        except llm.ErrorHTTP as e:
            if e.status in (401, 402, 403):
                raise AccesoDenegado(str(e)) from e
            transitorio = e.status == 429 or e.status >= 500
            if intento == INTENTOS:
                raise ServicioNoDisponible(str(e)) if transitorio else e
        except (requests.ConnectionError, requests.Timeout) as e:
            if intento == INTENTOS:
                raise ServicioNoDisponible(f"{type(e).__name__}: {e}") from e
        except (ValueError, KeyError, IndexError, TypeError):    # JSON o forma de la respuesta
            if intento == INTENTOS:
                raise
        time.sleep(espera_s)
