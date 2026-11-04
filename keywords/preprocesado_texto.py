"""Preprocesado determinista del texto de una convocatoria para estandarizarla.

Funciones puras (solo biblioteca estándar): sin base de datos, sin red, sin
LLM ni embeddings. Testeable en aislado, como resolucion_fechas.py.

Orden (design.md D7):
1. documentos_relevantes(): fuera formularios por nombre y duplicados.
2. preparar_texto():
   a. une los chunks de cada documento sin el solape;
   b. detecta el idioma y prefiere el castellano;
   c. quita índice, cabeceras de boletín y preámbulo;
   d. si supera el tope, selecciona fragmentos por densidad de términos.
"""

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field

ALERTA_SIN_CASTELLANO = "Texto sin versión en castellano"
ALERTA_SELECCION = "Texto seleccionado por tamaño"

# ── 1. Formularios y duplicados ──────────────────────────────────────────────

_FORMULARIO_RE = re.compile(
    r"solicitud"
    r"|declaraci[oó]n\s+responsable"
    r"|ficha\s+de\s+(?:terceros|acreedores)"
    r"|representaci[oó]n"
    r"|autobaremaci[oó]n"
    r"|cuestionario"
    r"|relaci[oó]n\s+de\s+(?:personas|socios)"
    r"|cartel"
    r"|emblema"
    r"|eskaera-orria"
    r"|(?<![a-z0-9])i[gn]\d{3}[a-z]-",
    re.IGNORECASE,
)
_EXCEPCION_GASTOS_RE = re.compile(
    r"gastos\s+elegibles|tipolog[ií]a\s+(?:de\s+)?gastos", re.IGNORECASE
)


def es_formulario(nombre: str) -> bool:
    nombre = (nombre or "").replace("_", " ")
    if _EXCEPCION_GASTOS_RE.search(nombre):
        return False
    return bool(_FORMULARIO_RE.search(nombre))


def documentos_relevantes(documentos: list[dict]) -> list[dict]:
    """Quita formularios y duplicados (misma URL o mismo nombre).

    `documentos`: dicts con al menos `id`, `nombre` y `url`, en el orden en
    que se quieren conservar (el primero de cada duplicado gana).
    """
    vistos_url, vistos_nombre, salida = set(), set(), []
    for doc in documentos:
        if es_formulario(doc.get("nombre", "")):
            continue
        url = (doc.get("url") or "").strip()
        nombre = " ".join((doc.get("nombre") or "").lower().split())
        if (url and url in vistos_url) or (nombre and nombre in vistos_nombre):
            continue
        if url:
            vistos_url.add(url)
        if nombre:
            vistos_nombre.add(nombre)
        salida.append(doc)
    return salida


# ── 2. Idioma ────────────────────────────────────────────────────────────────

_PALABRAS_IDIOMA = {
    "castellano": {"el", "los", "las", "del", "que", "para", "con", "por", "y"},
    "catalan": {"els", "les", "amb", "per", "dels", "i"},
    "euskera": {"eta", "da", "du", "dira"},
    "gallego": {"da", "das", "do", "dos", "coa", "para", "e", "non"},
}
# Las palabras que aparecen en más de un idioma no puntúan.
_COMPARTIDAS = {
    p for idioma, ps in _PALABRAS_IDIOMA.items() for p in ps
    if any(p in otras for otro, otras in _PALABRAS_IDIOMA.items() if otro != idioma)
}
_PALABRAS_IDIOMA = {i: ps - _COMPARTIDAS for i, ps in _PALABRAS_IDIOMA.items()}
_SUFIJOS_EUSKERA = ("ko", "ren")
_MIN_PALABRAS_IDIOMA = 200
_MUESTRA_PALABRAS = 5000
_UMBRAL_MIXTO = 0.30


def detectar_idioma(texto: str) -> str:
    """'castellano' | 'catalan' | 'euskera' | 'gallego' | 'mixto'."""
    palabras = re.findall(r"\w+", texto.lower())
    if len(palabras) < _MIN_PALABRAS_IDIOMA:
        return "mixto"
    cuenta = dict.fromkeys(_PALABRAS_IDIOMA, 0)
    for p in palabras[:_MUESTRA_PALABRAS]:
        for idioma, ps in _PALABRAS_IDIOMA.items():
            if p in ps:
                cuenta[idioma] += 1
        if len(p) > 4 and p.endswith(_SUFIJOS_EUSKERA):
            cuenta["euskera"] += 1
    total = sum(cuenta.values())
    if not total:
        return "mixto"
    orden = sorted(cuenta.items(), key=lambda kv: kv[1], reverse=True)
    if orden[1][1] / total > _UMBRAL_MIXTO:
        return "mixto"
    return orden[0][0]


# ── 3. Unión sin solape ──────────────────────────────────────────────────────

_VENTANA_SOLAPE = 1500
_MIN_SOLAPE = 20


def _solape(anterior: str, siguiente: str) -> int:
    """Longitud del sufijo más largo de `anterior` que es prefijo de `siguiente`."""
    maximo = min(_VENTANA_SOLAPE, len(anterior), len(siguiente))
    for k in range(maximo, _MIN_SOLAPE - 1, -1):
        if anterior.endswith(siguiente[:k]):
            return k
    return 0


def unir_chunks(chunks: list[str]) -> list[str]:
    """Devuelve los chunks sin el solape con el anterior, listos para concatenar.

    Un chunk sin solape empieza con un espacio para no pegar palabras.
    """
    piezas, anterior = [], None
    for chunk in chunks:
        if anterior is None:
            piezas.append(chunk)
        else:
            k = _solape(anterior, chunk)
            piezas.append(chunk[k:] if k else " " + chunk)
        anterior = chunk
    return piezas


# ── 4. Limpieza ──────────────────────────────────────────────────────────────

# Entrada de índice: título corto, puntos guía y número de página. Un tramo
# de índice son 5 o más entradas seguidas.
# Cada entrada es atómica — (?=(…))\1, equivalente portable de (?>…): sin
# ello el prefijo y los puntos guía se reparten los mismos puntos de muchas
# formas y, si faltan entradas para llegar a 5 (p. ej. una tabla de criterios
# "Plan....6 puntos"), el backtracking es catastrófico (minutos por texto).
_ENTRADA_INDICE = r"[^\n]{0,160}?(?:\.\s?){4,}\s*\d+"
_INDICE_RE = re.compile(rf"(?:(?=({_ENTRADA_INDICE}))\1\s*){{5,}}")
_CABECERA_RE = re.compile(
    r"BOLET[IÍ]N OFICIAL DE(?:L|\sLA)?(?:\s+[A-ZÁÉÍÓÚÑ'’]{2,}){1,4}"
    r"|LEGISLACI[OÓ]N CONSOLIDADA"
    r"|N[uú]m\.\s?\d+[^\n]{0,80}?P[aá]g\.\s?\d+"
    r"|P[aá]gina\s\d+(?:\sde\s\d+)?"
    r"|cve:\s?[A-Za-z0-9-]+"
    r"|https?://www\.boe\.es\S*"
)
_ENCABEZADO_RE = re.compile(
    r"Art[ií]culo\s+(?:1(?!\d)|primero)\s*[.º]"
    r"|Base\s+(?:1(?!\d)|primera)"
    r"|Primero\s*[.\-–]"
)


def _dentro(pos: int, tramos: list[tuple[int, int]]) -> bool:
    return any(a <= pos < b for a, b in tramos)


def tramos_a_quitar(texto: str) -> list[tuple[int, int]]:
    """Tramos [inicio, fin) de índice, cabeceras y preámbulo."""
    indice = [m.span() for m in _INDICE_RE.finditer(texto)]
    tramos = indice + [m.span() for m in _CABECERA_RE.finditer(texto)]
    for m in _ENCABEZADO_RE.finditer(texto):
        if not _dentro(m.start(), tramos):
            if m.start() > 0:
                tramos.append((0, m.start()))
            break
    return tramos


def _limpiar_piezas(piezas: list[str]) -> list[str]:
    """Aplica la limpieza al texto unido y la reparte de nuevo por piezas.

    La limpieza mira el texto completo (un índice o una cabecera pueden
    cruzar el borde de un chunk) pero el tope necesita las piezas.
    """
    texto = "".join(piezas)
    tramos = sorted(tramos_a_quitar(texto))
    limpias, inicio = [], 0
    for pieza in piezas:
        fin = inicio + len(pieza)
        conservado, pos = [], inicio
        for a, b in tramos:
            if b <= pos or a >= fin:
                continue
            if a > pos:
                conservado.append(texto[pos:a])
            pos = max(pos, b)
        if pos < fin:
            conservado.append(texto[pos:fin])
        limpia = " ".join("".join(conservado).split())
        if limpia:
            limpias.append(limpia)
        inicio = fin
    return limpias


# ── 5. Tope y selección ──────────────────────────────────────────────────────

_TERMINOS_RE = re.compile(
    r"beneficiari|requisit|cuant|importe|gastos subvencionables|plazo|solicitud"
    r"|criterios de valoracion|puntuacion|compatib|minimis|cnae|plantilla|pyme"
)


def quitar_tildes(texto: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c)
    )


def _densidad(pieza: str) -> float:
    return len(_TERMINOS_RE.findall(quitar_tildes(pieza.lower()))) / max(len(pieza), 1)


def seleccionar(piezas: list[str], tope: int) -> list[int]:
    """Índices de las mejores piezas por densidad de términos hasta el tope,
    en orden original."""
    ranking = sorted(range(len(piezas)), key=lambda i: (-_densidad(piezas[i]), i))
    elegidas, usado = set(), 0
    for i in ranking:
        coste = len(piezas[i]) + 1
        if usado + coste <= tope:
            elegidas.add(i)
            usado += coste
    return sorted(elegidas)


# ── Entrada completa ─────────────────────────────────────────────────────────

@dataclass
class TextoPreparado:
    texto: str
    documentos_usados: list[int]
    seleccionado: bool = False
    alertas: list[str] = field(default_factory=list)


def preparar_texto(documentos: list[dict], tope: int) -> TextoPreparado:
    """`documentos`: relevantes, cada uno con `id`, `nombre` y `chunks`
    (textos ya ordenados por `orden`)."""
    unidos = []
    for doc in documentos:
        piezas = unir_chunks(doc["chunks"])
        unidos.append((doc, piezas, detectar_idioma("".join(piezas))))

    alertas = []
    if any(idioma == "castellano" for _, _, idioma in unidos):
        unidos = [u for u in unidos if u[2] in ("castellano", "mixto")]
    elif any(idioma != "mixto" for _, _, idioma in unidos):
        alertas.append(ALERTA_SIN_CASTELLANO)

    bloques = []  # (cabecera, piezas limpias) por documento
    for doc, piezas, _ in unidos:
        limpias = _limpiar_piezas(piezas)
        if limpias:
            bloques.append((doc, limpias))

    cabeceras = {doc["id"]: f"=== Documento: {doc['nombre']} ===" for doc, _ in bloques}
    total = sum(len(cabeceras[d["id"]]) + 1 + sum(len(p) + 1 for p in ps) for d, ps in bloques)
    seleccionado = total > tope
    if seleccionado:
        alertas.append(ALERTA_SELECCION)
        presupuesto = tope - sum(len(c) + 2 for c in cabeceras.values())
        # Unidades de todos los documentos juntas, para que el tope sea global.
        unidades = [(n, p) for n, (_, ps) in enumerate(bloques) for p in ps]
        por_bloque = [[] for _ in bloques]
        for i in seleccionar([p for _, p in unidades], max(presupuesto, 0)):
            n, pieza = unidades[i]
            por_bloque[n].append(pieza)
        bloques = [(d, ps) for (d, _), ps in zip(bloques, por_bloque) if ps]

    texto = "\n\n".join(
        cabeceras[d["id"]] + "\n" + " ".join(ps) for d, ps in bloques
    )
    return TextoPreparado(
        texto=texto,
        documentos_usados=[d["id"] for d, _ in bloques],
        seleccionado=seleccionado,
        alertas=alertas,
    )


def hash_texto(hechos: dict, texto: str) -> str:
    """SHA-256 de la serialización canónica de los hechos BDNS más el texto."""
    canon = json.dumps(
        {"hechos": hechos, "texto": texto},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str,
    )
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()
