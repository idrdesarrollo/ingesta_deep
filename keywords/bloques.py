"""Bloque de la ficha v2 de cada fragmento de documento (documento_chunks.bloque).

Lo comparten la ingesta de documentos (ingest_documentos.py, en docker) y
clasificarBloques.py (paso diario y relleno, en el .venv): un solo catálogo,
un solo detector de títulos y un solo prompt.

- Títulos de sección: es_titulo() / titulo_limpio() (es, ca, gl, eu).
- Reglas: bloque_de_titulo() y bloque_por_titulo(), solo cuando el título está
  dentro del propio fragmento -> bloque_origen='titulo', VERSION_TITULO.
- LLM (Ollama local): clasificar_llm() -> bloque_origen='llm', version_llm().

El catálogo (BLOQUES) es el del CHECK chk_chunks_bloque de la migración 011:
cambiarlo exige otra migración. Si cambian las reglas, sube VERSION_TITULO; si
cambia el prompt, VERSION_PROMPT. clasificarBloques.py reclasifica lo que tenga
otra bloque_version.

Solo depende de la biblioteca estándar y de requests: la imagen docker de la
ingesta también lo copia.
"""
import json
import os
import re
import unicodedata

import requests

# --- Títulos de sección (es / ca / gl / eu) ------------------------------------
# Un título es una línea que abre una sección: «Artículo 5. Beneficiarios»,
# «Base 3», «Article 2. Objecte», «Artigo 4», «3. artikulua. Xedea»,
# «Primero. Objeto», «12. OBLIGACIONES». No lo son las citas que empiezan una
# línea tras un salto («artículo 68.2 de la Ley…», «Artículo 5 de la Ley…») ni
# los elementos de lista largos («1. Los solicitantes deberán…»).
_ORD = (r"(?:[úu]nic[oa]|primer[oa]?|segund[oa]|tercer[oa]?|cuart[oa]|quint[oa]|sext[oa]"
        r"|s[ée]ptim[oa]|octav[oa]|noven[oa]|d[ée]cim[oa]|primeir[oa]|terceir[oa]|segona|quarta|[a-z]+ena)")
_NUM = (rf"(?:(?:\d{{1,3}}(?:\.\d{{1,2}})?|\d{{1,3}}[ºª°a])(?:\s+bis)?|[IVXLC]{{1,6}}|[A-Z]|{_ORD}"
        rf"|(?:final|adicional|transitoria|derogatoria|addicional|transit[òo]ria)(?:\s+{_ORD})?)")
_KW = (r"(?:art[íi]culo|artigo|article|base|anexo|annex|disposici[óo]n?|cap[íi]tulo|cap[íi]tol"
       r"|secci[óo]n?|apartado|apartat|t[íi]tulo|t[íi]tol)")
# La palabra clave, en cualquier caja; lo que sigue a la numeración, en
# mayúscula o nada («Artículo 3 establece…» no es un título).
_RE_TIT_KW = re.compile(rf"^{_KW}\s+{_NUM}\.?(?:\s*[.\-–:)]+\s*|\s+|$)(?-i:$|[A-ZÁÉÍÓÚÑÇ¿«\"(])",
                        re.IGNORECASE)
_RE_TIT_EU = re.compile(rf"^{_NUM}\.?\s*(?:artikulua|eranskina|kapitulua|atala|xedapena|oinarria)\b",
                        re.IGNORECASE)
_RE_TIT_ORD = re.compile(r"^(?:Primer[oa]|Segund[oa]|Tercer[oa]|Cuart[oa]|Quint[oa]|Sext[oa]"
                         r"|S[ée]ptim[oa]|Octav[oa]|Noven[oa]|D[ée]cim[oa]\w*|Primeir[oa]|Terceir[oa])"
                         r"\s*[.\-–:]+\s*[A-ZÁÉÍÓÚ]")
_RE_TIT_NUM = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,2})\s*[.\-–)]+\s*([A-ZÁÉÍÓÚÑÇ].*)$")
# Tras «Artículo 5»: si sigue «de», «del», «y»… es una cita, no un título.
_RE_CITA = re.compile(r"^\S+\s+\S+\s+(?:de|del|da|do|y|e|i|en|apartado)\b", re.IGNORECASE)
_MAX_TITULO_NUM = 80     # un «12. Obligaciones» más largo es un elemento de lista
_MAX_TITULO = 120        # longitud máxima del título guardado en `seccion`


# Una línea que empieza en minúscula sigue a la anterior. Si empieza por una
# marca de lista («a) …», «b. …»), no: la lista va debajo de un título.
_RE_CONTINUA = re.compile(r"^(?![a-zñ][).]\s)[a-zñáéíóúàèòïüç]")


def es_titulo(linea: str, siguiente: str = None) -> bool:
    """True si `linea` (una línea completa del texto) abre una sección.

    `siguiente` es el texto que viene detrás (la línea siguiente). Sirve para
    los numerados sin palabra clave: «3. Era berean, ezingo dira erakunde
    onuradun izan» seguido de «izaera bereko…» es un elemento de lista que el
    PDF partió en dos líneas, no un título."""
    linea = linea.strip()
    if not linea or linea[0].islower():
        return False
    if _RE_TIT_KW.match(linea) or _RE_TIT_EU.match(linea) or _RE_TIT_ORD.match(linea):
        return not _RE_CITA.match(linea)
    if len(linea) >= _MAX_TITULO_NUM:
        return False
    m = _RE_TIT_NUM.match(linea)
    if not m:
        return False
    resto = m.group(2)
    letras = [ch for ch in resto if ch.isalpha()]
    palabras = len(resto.split())
    if letras and sum(ch.isupper() for ch in letras) / len(letras) > 0.8:
        return palabras <= 12                       # «12. OBLIGACIONES DE LOS BENEFICIARIOS»
    # «5. Beneficiarios.»: corto, sin acabar como una frase que sigue y sin que
    # la línea siguiente lo continúe en minúscula
    if siguiente and _RE_CONTINUA.match(siguiente.strip()):
        return False
    return palabras <= 9 and not re.search(r"[,;:]$|\b(?:de|la|el|y|e|i|que|los|las|a)$", resto)


def titulo_limpio(linea: str) -> str:
    """El título de una línea que es_titulo() acepta. Si la línea sigue con el
    cuerpo («Artículo 2. Objeto. Las presentes bases…»), se queda con
    numeración + nombre: hasta el primer punto tras el nombre. No cambia los
    espacios de dentro: el título tiene que poder buscarse en el texto."""
    linea = linea.strip()
    if len(linea) <= _MAX_TITULO:
        return linea
    m = re.match(r"^(\S+\s+\S+?[.\-–:)]?\s+[^.]{1,100}\.)\s", linea)
    return (m.group(1) if m else linea[:_MAX_TITULO]).strip()


# --- Bloque de la ficha v2 a partir del título ----------------------------------
# Catálogo cerrado: el mismo que el CHECK chk_chunks_bloque de la migración 011.
VERSION_TITULO = "titulo-1"          # súbela si cambian las reglas o el detector
# (bloque, patrón sobre el título en minúsculas y sin tildes). El orden es la
# prioridad: «Criterios de valoración de las solicitudes» es criterios y no
# plazos; «Plazo de resolución» es procedimiento y no plazos de presentación.
_BLOQUES = [(b, re.compile(p)) for b, p in [
    ("criterios_valoracion", r"criteris? de valoraci|criteris? d.avaluaci|criteri\w* (?:\w+ )?de (?:valoraci|avaliaci"
                             r"|selecci|puntuaci|baremaci|adjudicaci|concesi|otorgamiento)|baremo|puntuaci"
                             r"|balorazio|valoracion d(?:e|as) (?:las )?solicitudes|ponderaci"),
    ("reintegro", r"no cumplir|reintegr|revocaci|incumpliment|graduaci|perdida del derecho|perdua"
                  r"|perda do dereito|itzul|sancion|infracci"),
    ("justificacion", r"justifica|xustifica|zuritze"),
    ("pago", r"\bpago|\babono|pagament|ordainket|anticip|bestreta"),
    ("compatibilidad", r"compatib|concurrencia (?:con|de) (?:otras )?(?:ayudas|subvenciones)|minimis"
                       r"|acumulaci|bateragarri"),
    ("publicidad", r"publicidad|difusi|publicitat|informacion y comunicaci|comunicacion y publicidad"
                   r"|logotip|imagen institucional"),
    ("obligaciones", r"obligacion|obligacio|obrigaci|compromisos? de (?:las|los) benef|betebehar"),
    ("gastos", r"actuacions subvencionables|diruz lagundu|no seran subvencionables|gastos?|despeses|despesa"
               r"|costes? (?:subvencionables|elegibles)|actuaciones subvencionables"
               r"|actividades subvencionables|inversiones|conceptos subvencionables|gastu"),
    ("cuantia", r"cuantia|quantia|contia|importe|financiaci|presupuest|credito|dotaci|pressupost|orcament"
                r"|intensidad|porcentaje|zenbateko|aurrekontu"),
    ("beneficiarios", r"benefici|requisit|destinatari|onuradun|entidades (?:solicitantes|beneficiarias)"
                      r"|solicitantes|elegib|exclusi"),
    ("procedimiento", r"(?:plazo|termini|prazo) (?:maximo )?(?:de|para) (?:la )?resolu|notificaci"),
    ("plazos_presentacion", r"plazo|termini|prazo|epe|solicitud|sol.licitud|presentaci|documentaci"
                            r"|forma de|lugar de|eskaer|aurkezp|tramitaci|subsanaci|esmena|emenda"),
    ("procedimiento", r"procedimient|procediment|procedemento|instrucci|resoluci|ebazpen"
                      r"|comision de (?:valoraci|evaluaci)|organo (?:competente|instructor|colegiado)"
                      r"|recursos?\b|aceptaci|renuncia|modificaci"),
    ("objeto", r"objeto|objecte|obxecto|finalidad|finalitat|xede|ambito|ambit|definicion"
               r"|actuaciones? (?:objeto|financiables)|programas?|lineas? de|actividades"),
    ("otro", r"protecci\w* de (?:sus )?(?:datos|dades)|datos personales|dades (?:de caracter )?personal"
             r"|datuen babes|tratamiento de (?:sus )?datos|aprobaci|entrada en vigor|efectos|eficacia"
             r"|dades personals|datos de caracter|regimen juridico|normativa|marco normativo|legislaci"
             r"|disposici|preambulo|exposicion de motivos|anexo|annex|eranskin|modelo de|formulario"
             r"|declaracion responsable|ficha"),
]]
BLOQUES = tuple(dict.fromkeys(b for b, _ in _BLOQUES))   # los 14, sin repetir


def _sin_tildes(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn")


def bloque_de_titulo(titulo):
    """Bloque de la ficha v2 al que pertenece una sección por su título, o None
    si el título no dice nada (p. ej. «Artículo 7» a secas)."""
    if not titulo:
        return None
    t = re.sub(r"\s+", " ", _sin_tildes(titulo.lower())).strip()   # incluye los espacios duros (U+00A0)
    if t[:1].isdigit():                              # «3.2. Plazo…», «3. artikulua…»
        t = re.sub(r"^[\d.\-–:)\s]+(?:[a-z]\)\s*)?", "", t)
    else:                                            # «Artículo 5.», «Base tercera –»
        t = re.sub(r"^\w+\s+\S+\s*[.\-–:)]*\s*", "", t)
    for bloque, rx in _BLOQUES:
        if rx.search(t):
            return bloque
    return None


# El título tiene que empezar en el primer cuarto del fragmento. En los
# fragmentos de antes del arreglo de trocear(), `seccion` es el ÚLTIMO título
# visto: en el ensayo del 2026-11-05, 2 de cada 3 lo tenían en la segunda mitad
# del texto, que es casi todo de la sección anterior. Los fragmentos nuevos
# empiezan por su título (posición 0).
MAX_POS_TITULO = 0.25


def _titulo_al_inicio(seccion, texto):
    """`seccion` sin espacios en los extremos si es un título real que empieza
    en el primer cuarto de `texto`; si no, None."""
    if not seccion or not texto:
        return None
    titulo = seccion.strip()
    pos = texto.find(titulo)
    if pos < 0 or pos > MAX_POS_TITULO * len(texto):
        return None
    if not es_titulo(titulo, texto[pos + len(titulo):].lstrip()):
        return None
    return titulo


def bloque_por_titulo(seccion, texto):
    """Bloque por reglas, solo si `seccion` es un título real que abre el
    fragmento (primer cuarto del texto); si no, None (lo clasificará el LLM).

    Vale para los fragmentos nuevos y para los de antes del arreglo de
    trocear(): allí la etiqueta de un fragmento era a veces el título que abría
    el SIGUIENTE (desfase), y no está en su texto o aparece al final."""
    titulo = _titulo_al_inicio(seccion, texto)
    return bloque_de_titulo(titulo) if titulo else None


def titulo_vigente(seccion, texto, anteriores=()):
    """Título que se le pasa al LLM como pista: el del propio fragmento si lo
    abre (ver _titulo_al_inicio); si no, el último título real entre las
    etiquetas de los fragmentos anteriores del mismo documento (`anteriores`,
    del más cercano al más lejano). En los fragmentos de antes del arreglo, ese
    es el título vigente al empezar el fragmento. None si no hay ninguno."""
    if _titulo_al_inicio(seccion, texto):
        return titulo_limpio(seccion)
    for s in anteriores:
        if s and es_titulo(s):
            return titulo_limpio(s)
    return None


# --- Clasificación con LLM (Ollama local) ---------------------------------------
# Probado el 2026-11-05 sobre 230 fragmentos (200 estratificados por grupo e
# idioma + 30 juzgados a mano): 25/30 y unos 3,8 fragmentos/s con 8 peticiones
# a la vez en una RTX 4060. Con temperatura 0 es casi determinista: repitiendo
# 1.000 fragmentos con el mismo mensaje cambia un 0,8 % (peticiones en paralelo).
# Sin título, el 27 % sale objeto (12 % con título), muchos con razón (inicios
# de documento, anuncios). Se probó una nota para ese caso, en INSTRUCCIONES y
# solo en el mensaje sin título: arreglaba pocos y estropeaba más (encabezados
# a cuantia, protección de datos a obligaciones). Descartada el 2026-11-05.
VERSION_PROMPT = "1"                 # súbela si cambian INSTRUCCIONES, MAX_TEXTO_LLM o el esquema
MODELO_LLM = os.environ.get("BLOQUES_MODELO", "qwen3:4b-instruct-2507-q8_0")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
MAX_TEXTO_LLM = 900                  # caracteres del fragmento que ve el modelo
ESQUEMA_LLM = {"type": "object",
               "properties": {"bloque": {"type": "string", "enum": list(BLOQUES)}},
               "required": ["bloque"], "additionalProperties": False}

# Siempre igual y al principio: el servidor reutiliza esa parte entre peticiones.
INSTRUCCIONES = """Clasificas fragmentos de bases reguladoras y convocatorias de subvenciones públicas españolas (en español, catalán, gallego o euskera) en UNO de 14 bloques, según de qué trata el fragmento.

Bloques:
- objeto: objeto, finalidad, ámbito, líneas o programas de ayuda, tipos de actuación que se apoyan.
- beneficiarios: quién puede pedir la ayuda, requisitos de los solicitantes, exclusiones, prohibiciones para ser beneficiario, unidad familiar.
- gastos: gastos, inversiones o actuaciones subvencionables y no subvencionables, periodo de ejecución del gasto.
- cuantia: importe o porcentaje de la ayuda, cuantía máxima, crédito presupuestario, dotación, reparto del crédito.
- criterios_valoracion: criterios de valoración o puntuación, baremo, desempates, ponderación.
- procedimiento: procedimiento de concesión, instrucción, comisión de valoración, resolución, plazo de resolución, notificaciones, recursos, aceptación, renuncia, modificación de la resolución.
- plazos_presentacion: plazo, forma y lugar de presentación de solicitudes, documentación que acompaña a la solicitud, subsanación.
- pago: pago o abono de la ayuda, anticipos, pagos parciales, garantías.
- justificacion: justificación de la ayuda, cuenta justificativa, facturas y justificantes de gasto y de pago, plazo de justificación.
- compatibilidad: compatibilidad o incompatibilidad con otras ayudas, concurrencia de ayudas, minimis.
- obligaciones: obligaciones y compromisos de los beneficiarios después de la concesión (mantener la actividad, someterse a control, conservar documentos, comunicar cambios).
- reintegro: reintegro, revocación, pérdida del derecho, incumplimientos y su graduación, infracciones y sanciones.
- publicidad: publicidad de la ayuda por el beneficiario, difusión, logotipos, información y comunicación.
- otro: todo lo demás: preámbulo, normativa aplicable, protección de datos, entrada en vigor, anexos y formularios, firmas, índices, texto que no es de las bases.

Recibes el título de la sección y el comienzo del fragmento. El título es una pista: es el último título encontrado antes del fragmento, y puede no corresponder si el texto ya trata de otra cosa. Decide por lo que dice el texto; si trata de varias cosas, elige la que ocupa más texto.
Responde solo con JSON: {"bloque": "<uno de los 14>"}"""


class OllamaNoDisponible(Exception):
    """Ollama no responde o no tiene el modelo: no es un fallo del fragmento."""


def version_llm(modelo: str = None) -> str:
    """bloque_version de lo que clasifica el LLM: prompt + modelo."""
    return f"llm-{VERSION_PROMPT}-{modelo or MODELO_LLM}"


def comprobar_ollama(modelo: str = None, url: str = None, timeout: int = 5) -> None:
    """Lanza OllamaNoDisponible si el servidor no responde o no tiene el modelo."""
    modelo, url = modelo or MODELO_LLM, url or OLLAMA_URL
    try:
        r = requests.get(f"{url}/api/tags", timeout=timeout)
        r.raise_for_status()
        nombres = {m.get("name") for m in r.json().get("models", [])}
    except Exception as e:
        raise OllamaNoDisponible(f"Ollama no responde en {url}: {e}") from e
    if modelo not in nombres:
        raise OllamaNoDisponible(f"Ollama no tiene el modelo {modelo} (ollama pull {modelo})")


def mensajes_llm(titulo, texto) -> list:
    fragmento = re.sub(r"\s+", " ", texto or "")[:MAX_TEXTO_LLM]
    return [{"role": "system", "content": INSTRUCCIONES},
            {"role": "user", "content": f"Título de la sección: {titulo or '(sin título)'}\n"
                                        f"Fragmento: {fragmento}"}]


def clasificar_llm(titulo, texto, modelo: str = None, url: str = None, timeout: int = 120) -> str:
    """Uno de BLOQUES para un fragmento. OllamaNoDisponible si no hay conexión
    con el servidor; cualquier otra excepción es un fallo de este fragmento."""
    cuerpo = {"model": modelo or MODELO_LLM, "messages": mensajes_llm(titulo, texto),
              "stream": False, "format": ESQUEMA_LLM, "think": False, "keep_alive": "10m",
              "options": {"temperature": 0, "num_ctx": 2048}}
    try:
        r = requests.post(f"{url or OLLAMA_URL}/api/chat", json=cuerpo, timeout=timeout)
    except requests.ConnectionError as e:
        raise OllamaNoDisponible(str(e)) from e
    r.raise_for_status()
    bloque = json.loads(r.json()["message"]["content"])["bloque"]
    if bloque not in BLOQUES:
        raise ValueError(f"el modelo devolvió un bloque fuera del catálogo: {bloque!r}")
    return bloque
