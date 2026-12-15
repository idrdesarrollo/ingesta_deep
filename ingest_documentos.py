"""
Ingesta de documentos → documento_chunks (nivel fragmento).

Por cada documento de una convocatoria ABIERTA todavía sin procesar:
    descargar PDF -> extraer texto (OCR si está escaneado) -> trocear por
    secciones/tamaño -> embeber cada fragmento con BGE-M3 -> insertar.

Bloque de la ficha (keywords/bloques.py): cada fragmento cuyo título está
dentro de su propio texto se guarda con el bloque de sus reglas
(bloque_origen='titulo'). El resto queda con bloque NULL y lo clasifica con el
LLM el paso clasificarBloques.py de ejecutar_ingesta.bat.

Es idempotente y reanudable: salta los documentos que ya tienen fragmentos,
y hace commit por documento (si se corta, continúa por el siguiente).

Errores: cada fallo de un documento (descarga -con su estado HTTP-,
extracción/OCR, o sin texto extraíble) se registra en errores_procesamiento
(etapa 'documento', keywords/registro_errores.py) y se sigue con el
siguiente. Un documento con MAX_INTENTOS_DOCUMENTO errores pendientes, o con
uno descartado, deja de seleccionarse (no gasta huecos de MAX_DOCS). Al
procesarse con éxito, sus errores pasan a 'resuelto'.

Conexiones (keywords/db.py, mismas DB_* que el robot): una transaccional
para los chunks (commit/rollback por documento) y otra en autocommit para el
registro de errores, que no puede depender del rollback del documento.

Se ejecuta en docker, NO en el .venv del robot: necesita PyMuPDF, OCR
(docTR/Tesseract) y torch con CUDA, que el robot no instala a propósito.
La imagen es docker/Dockerfile.ingesta (dependencias en
docker/requirements-ingesta.txt) y el servicio `ingesta` de docker-compose.yml,
que pasa las DB_* del .env del proyecto. fitz, torch y sentence-transformers
se importan dentro de las funciones que los usan: así los tests del .venv
pueden importar este módulo.

OCR para PDFs escaneados: docTR en GPU (preferente) o Tesseract
(spa/cat/glg/eus) de respaldo. Si ninguno funciona, el documento se omite.

Uso:
    docker compose run --rm ingesta                    # MAX_DOCS=2000 por defecto
    docker compose run --rm -e MAX_DOCS=20 ingesta     # prueba corta para medir volumen
"""
import io
import os
import re
import sys

import requests
from psycopg2.extras import execute_batch

from keywords.bloques import VERSION_TITULO, bloque_por_titulo, es_titulo, titulo_limpio
from keywords.db import conectar, conectar_transaccional
from keywords.registro_errores import MAX_INTENTOS_DOCUMENTO, Ejecucion

# --- Configuración -----------------------------------------------------------
MODEL_NAME = os.environ.get("BGE_MODEL", "BAAI/bge-m3")
DEVICE     = os.environ.get("EMBEDDER_DEVICE", "cuda")
MAX_DOCS   = os.environ.get("MAX_DOCS", "2000")          # límite de documentos por corrida (vacío = todos)
MAX_CHARS  = int(os.environ.get("CHUNK_CHARS", "1800"))   # tamaño máx. de fragmento
OVERLAP    = int(os.environ.get("CHUNK_OVERLAP", "200"))  # solapamiento entre fragmentos

# Alcance: por ahora, solo convocatorias abiertas. Para ampliar, edita el WHERE
# de la consulta en procesar() (p.ej. añadir nivel_scoring IN ('azul','oportunidad')).

_HEADERS   = {"User-Agent": "oceano-azul-ingest/1.0"}



# --- Descarga y extracción ---------------------------------------------------
def descargar_pdf(url: str, timeout: int = 30) -> bytes:
    r = requests.get(url, headers=_HEADERS, timeout=timeout)
    r.raise_for_status()
    return r.content


def extraer_texto(pdf_bytes: bytes) -> str:
    import fitz  # PyMuPDF
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    texto = "\n".join(pagina.get_text() for pagina in doc)
    doc.close()
    return texto


_OCR_IDIOMAS = ("spa", "cat", "glg", "eus")
_OCR_DPI = 200
_OCR_LOTE = 16          # páginas por lote en docTR (acota RAM/VRAM en PDFs largos)
_doctr = None           # predictor docTR cargado una vez; False si no se puede usar


def _cargar_doctr():
    """Carga docTR en GPU la primera vez. Sin GPU o sin docTR devuelve None (-> Tesseract)."""
    global _doctr
    if _doctr is None:
        try:
            import torch
            from doctr.models import ocr_predictor
            if not torch.cuda.is_available():
                raise RuntimeError("sin GPU CUDA")
            _doctr = ocr_predictor(pretrained=True).to("cuda").eval()
            print("OCR: docTR en GPU")
        except Exception as e:
            print(f"OCR: docTR no disponible ({e}); se usa Tesseract")
            _doctr = False
    return _doctr or None


def _paginas_rgb(doc):
    import fitz
    import numpy as np
    for pagina in doc:
        pix = pagina.get_pixmap(dpi=_OCR_DPI, colorspace=fitz.csRGB, alpha=False)
        yield np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)


def _ocr_doctr(modelo, pdf_bytes: bytes) -> str:
    import fitz
    import torch
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    out, lote = [], []
    try:
        with torch.inference_mode():
            for img in _paginas_rgb(doc):
                lote.append(img)
                if len(lote) == _OCR_LOTE:
                    out.append(modelo(lote).render())
                    lote = []
            if lote:
                out.append(modelo(lote).render())
    finally:
        doc.close()
    return "\n".join(out)


def intentar_ocr(pdf_bytes: bytes) -> str:
    """OCR de respaldo para PDFs escaneados: docTR en GPU si está disponible, si no Tesseract.
    Devuelve '' si ningún motor funciona."""
    modelo = _cargar_doctr()
    if modelo:
        try:
            return _ocr_doctr(modelo, pdf_bytes)
        except Exception as e:
            print(f"Error en OCR docTR ({e}); se reintenta con Tesseract")
    return _ocr_tesseract(pdf_bytes)


def _ocr_tesseract(pdf_bytes: bytes) -> str:
    try:
        import fitz
        import pytesseract
        from PIL import Image
    except ImportError as e:
        print(f"OCR no disponible ({e}); instala: pip install pytesseract pillow")
        return ""
    try:
        if os.name == "nt":                             # en Docker/Linux está en el PATH
            pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
        # Idiomas cooficiales; se usan solo los que tengan .traineddata instalado
        disponibles = set(pytesseract.get_languages(config=""))
        langs = "+".join(l for l in _OCR_IDIOMAS if l in disponibles) or "spa"
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        out = []
        for pagina in doc:
            pix = pagina.get_pixmap(dpi=_OCR_DPI)
            img = Image.open(io.BytesIO(pix.tobytes("png")))
            out.append(pytesseract.image_to_string(img, lang=langs))
        doc.close()
        return "\n".join(out)
    except Exception as e:
        print(f"Error en OCR: {e}")
        return ""


# --- Troceado ----------------------------------------------------------------
def _limpiar(texto: str) -> str:
    texto = texto.replace("\x00", " ")
    texto = re.sub(r"[ \t]+", " ", texto)
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    return texto.strip()


def _split_largo(p: str, max_chars: int) -> list:
    """Parte un párrafo enorme (sin saltos) en trozos de max_chars."""
    if len(p) <= max_chars:
        return [p]
    return [p[i:i + max_chars] for i in range(0, len(p), max_chars)]


def trocear(texto: str, max_chars: int = MAX_CHARS, overlap: int = OVERLAP) -> list:
    """Devuelve [(seccion, texto_fragmento), ...].

    Cada título real (es_titulo) abre un fragmento nuevo, sin solapamiento con
    la sección anterior, y `seccion` es su título limpio. Una sección más larga
    que max_chars se parte por párrafos con `overlap` caracteres de
    solapamiento, y sus fragmentos heredan el título. Títulos seguidos sin
    texto entre medias («CAPÍTULO I» + «Artículo 1. Objeto») van al mismo
    fragmento, con el último como sección. Antes del primer título, None."""
    texto = _limpiar(texto)
    chunks, seccion, buffer, solo_titulos = [], None, "", True

    def cerrar():
        if buffer.strip():
            chunks.append((seccion, buffer.strip()))

    lineas = [l.strip() for l in texto.split("\n") if l.strip()]
    for i, linea in enumerate(lineas):
        if es_titulo(linea, lineas[i + 1] if i + 1 < len(lineas) else None):
            if not solo_titulos:                        # cierra la sección anterior...
                cerrar()
                buffer = ""
            seccion, solo_titulos = titulo_limpio(linea), True   # ...antes de cambiar de título
        else:
            solo_titulos = False
        for p in _split_largo(linea, max_chars):
            if buffer and len(buffer) + len(p) + 1 > max_chars:
                cerrar()
                buffer = buffer[-overlap:]              # solapamiento dentro de la sección
            buffer += (" " if buffer else "") + p
    cerrar()
    return chunks


# --- Proceso principal -------------------------------------------------------
# Documentos de convocatorias abiertas canónicas aún sin chunks, salvo los
# agotados (MAX_INTENTOS_DOCUMENTO o más errores pendientes) o con algún error
# descartado: esos ya no se intentan.
SQL_SELECCION = """
    SELECT d.id, d.convocatoria_id, c.codigo_bdns, d.url, d.nombre
    FROM documentos d
    JOIN convocatorias c ON c.id = d.convocatoria_id
    WHERE c.estado_vigencia = 'Abierta'
      AND d.url IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM documento_chunks dc WHERE dc.documento_id = d.id)
      AND c.tipo_convocatoria IN ('Concurrencia competitiva - canónica', 'Concesión directa - canónica')
      AND d.id NOT IN (
          SELECT e.documento_id FROM errores_procesamiento e
          WHERE e.etapa = 'documento' AND e.documento_id IS NOT NULL
          GROUP BY e.documento_id
          HAVING count(*) FILTER (WHERE e.estado = 'pendiente') >= %s
              OR count(*) FILTER (WHERE e.estado = 'descartado') > 0)
    ORDER BY d.convocatoria_id
"""

SQL_INSERT_CHUNK = (
    "INSERT INTO documento_chunks "
    "(documento_id, convocatoria_id, orden, seccion, texto, n_tokens, embedding, "
    "bloque, bloque_origen, bloque_version) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


def _bloque(seccion, texto) -> tuple:
    """(bloque, bloque_origen, bloque_version) por reglas, solo si el título está
    dentro del fragmento; si no, (None, None, None): lo clasifica el paso
    clasificarBloques.py de ejecutar_ingesta.bat con el LLM."""
    bloque = bloque_por_titulo(seccion, texto)
    return (bloque, "titulo", VERSION_TITULO) if bloque else (None, None, None)


def consulta_seleccion(max_docs=MAX_DOCS):
    """(sql, params) de la selección de documentos, con LIMIT si max_docs."""
    sql, params = SQL_SELECCION, [MAX_INTENTOS_DOCUMENTO]
    if max_docs:
        sql += " LIMIT %s"
        params.append(int(max_docs))
    return sql, tuple(params)


MIN_PALABRAS = 0.3      # proporción mínima de palabras reales para dar el texto por bueno
_PUNTUACION = ".,;:()¿?¡!\"«»'’[]-–/"
_PALABRA_RE = re.compile(r"^[^\W\d_]{2,}$")


def legible(texto: str) -> bool:
    """¿Es texto o basura? Un PDF con fuentes sin mapa Unicode da caracteres
    sin sentido (`;0?CI=XYg_…`) en vez de palabras: hay que leerlo con OCR.
    Medido sobre 4.938 documentos: los ilegibles tienen < 14 % de palabras
    (de 2+ letras, sin cifras) y los buenos > 40 %, también los de tablas."""
    tokens = [t.strip(_PUNTUACION) for t in texto.split()]
    tokens = [t for t in tokens if t]
    if not tokens:
        return False
    palabras = sum(1 for t in tokens if _PALABRA_RE.match(t))
    return palabras / len(tokens) >= MIN_PALABRAS


def obtener_texto(url: str) -> str:
    """Descarga el PDF y extrae su texto; OCR si parece escaneado (casi sin
    texto) o si el texto extraído no es legible."""
    pdf = descargar_pdf(url)
    texto = extraer_texto(pdf)
    if len(texto.strip()) < 200 or not legible(texto):
        texto = intentar_ocr(pdf)
    return texto


def procesar_documento(conn, cur, fila, model, ejecucion, obtener=obtener_texto) -> int:
    """Descarga, trocea, embebe e inserta un documento. Devuelve los chunks
    insertados (0 si falló: el fallo queda registrado y no se propaga)."""
    doc_id, conv_id, codigo_bdns, url, nombre = fila
    datos = dict(codigo_bdns=codigo_bdns, convocatoria_id=conv_id, documento_id=doc_id,
                 contexto={"url": url, "nombre": nombre})
    try:
        chunks = trocear(obtener(url))
        if not chunks:
            print(f"  · doc {doc_id}: sin texto extraíble (¿escaneado sin OCR?), se omite")
            ejecucion.registrar("documento", "sin texto extraíble (¿escaneado sin OCR?)",
                                tipo_error="SinTextoExtraible", **datos)
            return 0

        textos = [c[1] for c in chunks]
        vecs = model.encode(textos, normalize_embeddings=True,
                            show_progress_bar=False, batch_size=64)
        filas = [
            (doc_id, conv_id, orden, seccion, txt, len(txt) // 4, vec) + _bloque(seccion, txt)
            for orden, ((seccion, txt), vec) in enumerate(zip(chunks, vecs))
        ]
        execute_batch(cur, SQL_INSERT_CHUNK, filas)
        conn.commit()                                   # progreso guardado por documento
    except Exception as e:
        conn.rollback()
        print(f"  ✗ doc {doc_id} ({url}): {e}", flush=True)
        ejecucion.registrar("documento", e, http_status=_http_status(e), **datos)
        return 0

    ejecucion.cerrar_documento(doc_id)
    print(f"  ✓ doc {doc_id} (conv {conv_id}): {len(chunks)} fragmentos", flush=True)
    return len(chunks)


def _http_status(error):
    if isinstance(error, requests.HTTPError) and error.response is not None:
        return error.response.status_code
    return None


def procesar(conn, model, ejecucion, obtener=obtener_texto) -> None:
    cur = conn.cursor()
    sql, params = consulta_seleccion()
    cur.execute(sql, params)
    docs = cur.fetchall()
    print(f"Documentos de convocatorias abiertas por procesar en esta corrida: {len(docs)}")

    total_chunks = 0
    for fila in docs:
        total_chunks += procesar_documento(conn, cur, fila, model, ejecucion, obtener)

    print(f"Hecho. Fragmentos insertados en esta corrida: {total_chunks}")


def main() -> None:
    from pgvector.psycopg2 import register_vector
    from sentence_transformers import SentenceTransformer

    db = conectar()                                     # registro de errores (autocommit)
    ejecucion = Ejecucion(db, "ingest_documentos")
    conn = None
    try:
        print(f"Cargando modelo {MODEL_NAME} en {DEVICE}...")
        # fp16 solo en GPU: en CPU es más lento que fp32 y algunas operaciones no lo soportan
        kwargs = {"torch_dtype": "float16"} if DEVICE.startswith("cuda") else {}
        model = SentenceTransformer(MODEL_NAME, device=DEVICE, model_kwargs=kwargs)

        conn = conectar_transaccional()                 # chunks: commit/rollback por documento
        register_vector(conn)
        procesar(conn, model, ejecucion)
    finally:
        print(ejecucion.resumen())
        if conn is not None:
            conn.close()
        db.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrumpido. Relanza el script para continuar por el siguiente documento.")
        sys.exit(1)
