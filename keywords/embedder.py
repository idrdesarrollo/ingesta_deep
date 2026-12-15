"""
Embeddings semánticos BGE-M3 (1024 dim) para la búsqueda RAG — sin LLM en el
camino de ingesta.

Calcula el embedding de cada convocatoria en el momento del alta/actualización
y lo persiste en convocatorias.embedding, para que las convocatorias nuevas no
dependan del backfill masivo (scripts/backfill_embeddings.py).

Puntos de entrada externos (ingesta, datBBDD.procesar_lote, tras el scoring):
    textos_para_lote(dats) -> calcular_lote(textos) -> guardar_lote(db, pares)
calcular_y_guardar(dat, db) es el mismo camino para una sola convocatoria.
"""

import os
from keywords.db import Database

_MODEL_NAME = os.environ.get("BGE_MODEL", "BAAI/bge-m3")
_model = None  # singleton perezoso: se carga una única vez por proceso


def _get_model():
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        print(f'[embedder] Cargando modelo {_MODEL_NAME}...')
        _model = SentenceTransformer(_MODEL_NAME)
    return _model


def _texto_para_embedder(descripcion: str, bases: str) -> str:
    """Texto que representa a la convocatoria. Debe coincidir con el usado en
    scripts/backfill_embeddings.py para no mezclar embeddings de dos criterios distintos."""
    partes = [descripcion or "", bases or ""]
    return "\n".join(p.strip() for p in partes if p and p.strip())


def _to_pg_vector(vec) -> str:
    """Formatea un vector como literal pgvector: '[0.123,0.456,...]'."""
    return '[' + ','.join(f'{x:.8f}' for x in vec) + ']'


def textos_para_lote(dats) -> list:
    """(convocatoria_id, texto) de cada convocatoria con texto. Las que no
    tienen ni descripción ni bases se saltan: no se les calcula embedding."""
    pares = []
    for dat in dats:
        texto = _texto_para_embedder(
            dat.get('descripcion'),
            dat.get('descripcionBasesReguladoras'),
        )
        if texto:
            pares.append((dat['id'], texto))
    return pares


def calcular_lote(textos) -> list:
    """Embeddings BGE-M3 normalizados (coseno = producto punto) de una lista
    de textos, en una llamada a encode. El vector de un texto en un lote
    coincide con el calculado solo salvo redondeo (similitud coseno ≥ 0,9999)."""
    textos = list(textos)
    if not textos:
        return []
    return list(_get_model().encode(textos, normalize_embeddings=True))


_SQL_GUARDAR_LOTE = '''
    UPDATE convocatorias c SET embedding = v.embedding
    FROM (VALUES %s) AS v (id, embedding)
    WHERE c.id = v.id
'''


def guardar_lote(db: Database, pares) -> None:
    """Guarda [(convocatoria_id, vector), ...] en UNA sentencia."""
    db.ejecutar_lote(_SQL_GUARDAR_LOTE,
                     [(conv_id, _to_pg_vector(vec)) for conv_id, vec in pares],
                     template='(%s::bigint, %s::vector)')


def calcular_y_guardar(dat: dict, db: Database) -> None:
    """Embedding de una sola convocatoria (un lote de 1), para quien lo use
    suelto. La ingesta usa textos_para_lote() + calcular_lote() +
    guardar_lote(). Propaga cualquier excepción."""
    pares = textos_para_lote([dat])
    if not pares:
        return
    ids = [conv_id for conv_id, _ in pares]
    guardar_lote(db, zip(ids, calcular_lote(t for _, t in pares)))
