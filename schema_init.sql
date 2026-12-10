-- =============================================================================
-- Océano Azul — Esquema PostgreSQL completo
-- Ejecutar con: psql -U postgres -d oceano_azul -f schema_init.sql
-- Requiere PostgreSQL 15+ con extensiones pgvector y uuid-ossp
-- Estado final del esquema: incluye las migraciones 003, 006 a 018.
-- =============================================================================

-- Crear base de datos (ejecutar como superusuario si no existe):
-- CREATE DATABASE oceano_azul;
-- \c oceano_azul

-- -----------------------------------------------------------------------------
-- Extensiones
-- -----------------------------------------------------------------------------
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS vector;          -- pgvector para embeddings

-- =============================================================================
-- 1. organos — Catálogo jerárquico de organismos BDNS (DIR3)
-- =============================================================================
CREATE TABLE IF NOT EXISTS organos (
    id          SERIAL PRIMARY KEY,
    codigo_dir3 TEXT UNIQUE,
    nivel1      TEXT NOT NULL,
    nivel2      TEXT,
    nivel3      TEXT,
    tipo        SMALLINT NOT NULL CHECK (tipo BETWEEN 1 AND 4),
    -- tipo: 1=Entidad Local, 2=Comunidad Autónoma, 3=Administración del Estado, 4=Otros

    -- ID numérico que BDNS usa internamente para este órgano (no tiene
    -- relación con `id`). Se resuelve por texto UNA vez en
    -- datBBDD.buscar_organo_id() y se persiste aquí para que
    -- resolverHistorial.py (V9) no tenga que repetir esa resolución frágil
    -- ni volver a llamar a /organos. NULL si no se pudo resolver (entonces
    -- V9 se marca 'sin_organo'). Añadido por migrations/008.
    id_bdns_nivel3 INTEGER
);

CREATE INDEX IF NOT EXISTS idx_organos_nivel1 ON organos (nivel1);
CREATE INDEX IF NOT EXISTS idx_organos_tipo   ON organos (tipo);

-- =============================================================================
-- 2. catalogo_items — Catálogos pequeños unificados
--    tipo: 'sector' | 'beneficiario' | 'instrumento' | 'finalidad' | 'reglamento' | 'objetivo'
-- =============================================================================
CREATE TABLE IF NOT EXISTS catalogo_items (
    id     SERIAL PRIMARY KEY,
    tipo   TEXT NOT NULL,
    codigo TEXT NOT NULL,
    nombre TEXT NOT NULL,
    UNIQUE (tipo, codigo)
);

CREATE INDEX IF NOT EXISTS idx_catalogo_tipo ON catalogo_items (tipo);

-- =============================================================================
-- 3. convocatorias — Tabla principal
-- =============================================================================
CREATE TABLE IF NOT EXISTS convocatorias (
    id                    BIGINT PRIMARY KEY,           -- id numérico BDNS
    codigo_bdns           TEXT UNIQUE NOT NULL,
    numero_convocatoria   TEXT,
    organo_id             INTEGER REFERENCES organos(id),
    descripcion           TEXT NOT NULL,
    descripcion_leng      TEXT,
    tipo_convocatoria     TEXT,
    sede_electronica      TEXT,
    presupuesto_total     NUMERIC(15, 2),
    fecha_recepcion       DATE NOT NULL,
    fecha_inicio_solicitud DATE,
    fecha_fin_solicitud   DATE,
    -- Origen de cada fecha (migración 014): bdns | texto | calculada; NULL sin fecha.
    fecha_inicio_origen   TEXT CONSTRAINT convocatorias_fecha_inicio_origen_check
                              CHECK (fecha_inicio_origen IN ('bdns', 'texto', 'calculada')),
    fecha_fin_origen      TEXT CONSTRAINT convocatorias_fecha_fin_origen_check
                              CHECK (fecha_fin_origen IN ('bdns', 'texto', 'calculada')),
    text_inicio           TEXT,
    text_fin              TEXT,
    abierto_indefinido    BOOLEAN NOT NULL DEFAULT FALSE,
    estado_vigencia       TEXT NOT NULL DEFAULT 'SinDatos'
                              CHECK (estado_vigencia IN
                                  ('Abierta', 'Cerrada', 'Pendiente', 'Indefinida', 'SinDatos')),
    bases_reguladoras     TEXT,
    url_bases_reguladoras TEXT,
    publica_diario_oficial BOOLEAN DEFAULT FALSE,
    ayuda_estado          TEXT,
    finalidad_id          INTEGER REFERENCES catalogo_items(id),
    reglamento_id         INTEGER REFERENCES catalogo_items(id),

    -- Arrays M:N (eliminan 5 tablas de unión)
    sectores_ids          INTEGER[] DEFAULT '{}',
    regiones_ids          INTEGER[] DEFAULT '{}',
    beneficiarios_ids     INTEGER[] DEFAULT '{}',
    instrumentos_ids      INTEGER[] DEFAULT '{}',
    objetivos_ids         INTEGER[] DEFAULT '{}',

    -- Score desnormalizado para dashboard sin JOIN
    score_pct             NUMERIC(5, 2),
    nivel_scoring         TEXT CHECK (nivel_scoring IN
                              ('azul', 'oportunidad', 'revisar', 'descartar')),

    -- Búsqueda semántica: BGE-M3 (1024 dim), normalizado -> coseno.
    -- Cambiado desde VECTOR(1536) por migrations/003. Mantener sincronizado.
    embedding             VECTOR(1024),

    -- Título corto y resumen generados con un LLM (resumirConvocatorias.py,
    -- keywords/resumen.py), solo para las convocatorias nuevas; se rehacen si
    -- cambian sus datos clave (resumen_huella, 017). El UPSERT de datBBDD.py no
    -- las toca. Añadidas por migrations/013.
    titulo                TEXT,
    resumen               TEXT,
    resumen_version       TEXT,                 -- prompt + modelo que las generó
    resumen_huella        TEXT,                 -- resumen.SQL_HUELLA de los datos que vio el modelo · 017
    -- Objetivo (015, 016): de las bases con citas (tabla objetivo_fuentes, 017) o,
    -- sin bases, de los datos de BDNS (origen 'bdns', se rehace con las bases).
    objetivo              TEXT,
    objetivo_origen       TEXT,                 -- 'bases' (citado) | 'bdns' (datos de BDNS) · 016

    -- Revisión en BDNS (017): huella del último detalle procesado por completo
    -- (el UPSERT la vacía; la escribe datBBDD al final del lote) y última vez
    -- que se pidió a BDNS (cadencia de updateInfo.py).
    bdns_hash             TEXT,
    revisada_at           TIMESTAMPTZ,

    procesada             BOOLEAN NOT NULL DEFAULT FALSE,
    fuente                TEXT NOT NULL DEFAULT 'bdns',
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_conv_resumen CHECK (
        (titulo IS NULL) = (resumen IS NULL) AND (titulo IS NULL) = (resumen_version IS NULL)),
    CONSTRAINT chk_conv_objetivo CHECK (
        (objetivo IS NULL) = (objetivo_origen IS NULL)
        AND (objetivo IS NULL OR titulo IS NOT NULL)
        AND (objetivo_origen IS NULL OR objetivo_origen IN ('bases', 'bdns')))
);

-- Listado principal del dashboard (index-only scan, solo procesadas)
CREATE INDEX IF NOT EXISTS idx_conv_dashboard
    ON convocatorias (estado_vigencia, score_pct DESC NULLS LAST)
    WHERE procesada = TRUE;

-- Job diario: actualizar convocatorias con fecha_fin vencida
CREATE INDEX IF NOT EXISTS idx_conv_abiertas
    ON convocatorias (fecha_fin_solicitud)
    WHERE estado_vigencia = 'Abierta';

-- Búsqueda full-text en español sobre descripción
CREATE INDEX IF NOT EXISTS idx_conv_fts
    ON convocatorias USING GIN (to_tsvector('spanish', descripcion));

-- Arrays: filtro 'convocatorias del sector/región/beneficiario X'
CREATE INDEX IF NOT EXISTS idx_conv_sectores   ON convocatorias USING GIN (sectores_ids);
CREATE INDEX IF NOT EXISTS idx_conv_regiones   ON convocatorias USING GIN (regiones_ids);
CREATE INDEX IF NOT EXISTS idx_conv_benef      ON convocatorias USING GIN (beneficiarios_ids);

-- Búsqueda semántica HNSW (pgvector) — válido para <1M filas
CREATE INDEX IF NOT EXISTS idx_conv_embedding
    ON convocatorias USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- =============================================================================
-- 4. documentos — Adjuntos de cada convocatoria
-- =============================================================================
CREATE TABLE IF NOT EXISTS documentos (
    id               SERIAL PRIMARY KEY,
    convocatoria_id  BIGINT NOT NULL REFERENCES convocatorias(id) ON DELETE CASCADE,
    nombre           TEXT NOT NULL,
    url              TEXT,
    fecha_mod        DATE,
    fecha_pub        DATE
);

CREATE INDEX IF NOT EXISTS idx_docs_conv ON documentos (convocatoria_id);
-- Requerido por el ON CONFLICT de datBBDD._guardar_documentos: permite reinsertar
-- sin borrar, de modo que los documentos sin cambios conservan su id.
-- Añadido por migrations/006. Mantener sincronizado.
CREATE UNIQUE INDEX IF NOT EXISTS idx_docs_conv_url ON documentos (convocatoria_id, url);

-- =============================================================================
-- 4a. anuncios — Anuncios de BDNS de cada convocatoria (extractos y otras
--     publicaciones en diarios oficiales). La escribe datBBDD._guardar_anuncios:
--     borra los que BDNS ya no lista y actualiza los demás (updated_at solo si
--     cambia algo). texto = texto_html en texto plano. Añadida por migrations/017.
-- =============================================================================
CREATE TABLE IF NOT EXISTS anuncios (
    convocatoria_id   BIGINT NOT NULL REFERENCES convocatorias(id) ON DELETE CASCADE,
    num_anuncio       BIGINT NOT NULL,              -- numAnuncio de BDNS
    titulo            TEXT,
    titulo_leng       TEXT,
    texto_html        TEXT,                         -- tal como lo da BDNS
    texto             TEXT,                         -- texto plano
    texto_leng        TEXT,                         -- otra lengua, texto plano
    url               TEXT,
    cve               TEXT,
    diario_oficial    TEXT,                         -- desDiarioOficial
    fecha_publicacion DATE,                         -- datPublicacion
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (convocatoria_id, num_anuncio)
);

CREATE INDEX IF NOT EXISTS idx_anuncios_fts ON anuncios USING GIN (
    to_tsvector('spanish', COALESCE(titulo, '') || ' ' || COALESCE(texto, '')));

-- =============================================================================
-- 4b. documento_chunks — Fragmentos de los documentos con su embedding
--     La escribe ingest_documentos.py (docker) y la lee estandarizarConvocatorias.py.
--     Venía de oceano-data; DDL tomada de la base de ingesta el 05/11/2026.
--     bloque / bloque_origen / bloque_version: bloque de la ficha v2 de cada
--     fragmento (keywords/bloques.py, clasificarBloques.py). Añadidas por
--     migrations/011. Mantener sincronizado.
-- =============================================================================
CREATE TABLE IF NOT EXISTS documento_chunks (
    id               BIGSERIAL PRIMARY KEY,
    documento_id     INTEGER NOT NULL REFERENCES documentos(id) ON DELETE CASCADE,
    convocatoria_id  BIGINT NOT NULL REFERENCES convocatorias(id) ON DELETE CASCADE,
    orden            INTEGER NOT NULL,              -- posición del fragmento en el documento
    seccion          TEXT,                          -- título de la sección (NULL antes del primero)
    texto            TEXT NOT NULL,
    n_tokens         INTEGER,
    embedding        VECTOR(1024),                  -- BGE-M3, normalizado
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    bloque           TEXT,                          -- NULL = sin clasificar
    bloque_origen    TEXT,                          -- 'titulo' | 'embedding' | 'llm'
    bloque_version   TEXT,                          -- versión del clasificador que lo asignó
    CONSTRAINT chk_chunks_bloque CHECK (
        bloque IN ('objeto', 'beneficiarios', 'gastos', 'cuantia', 'criterios_valoracion',
                   'procedimiento', 'plazos_presentacion', 'pago', 'justificacion',
                   'compatibilidad', 'obligaciones', 'reintegro', 'publicidad', 'otro')),
    CONSTRAINT chk_chunks_bloque_origen CHECK (
        bloque_origen IN ('titulo', 'embedding', 'llm')
        AND (bloque_origen IS NULL) = (bloque IS NULL))
);

CREATE INDEX IF NOT EXISTS idx_chunks_conv ON documento_chunks (convocatoria_id);
CREATE INDEX IF NOT EXISTS idx_chunks_embedding
    ON documento_chunks USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
CREATE INDEX IF NOT EXISTS idx_chunks_fts
    ON documento_chunks USING GIN (to_tsvector('spanish', texto));
-- Filtro por bloque (y bloque + convocatoria). Añadido por migrations/011.
CREATE INDEX IF NOT EXISTS idx_chunks_bloque
    ON documento_chunks (bloque, convocatoria_id) WHERE bloque IS NOT NULL;

-- =============================================================================
-- 4c. objetivo_fuentes — Fragmentos que cita el objetivo (origen 'bases') de
--     una convocatoria, en el orden de la cita. La escribe
--     resumirConvocatorias.py. Con FK en cascada: al borrar un documento (y sus
--     fragmentos) la cita desaparece. Sustituye a la columna
--     convocatorias.objetivo_fuentes BIGINT[]. Añadida por migrations/017.
-- =============================================================================
CREATE TABLE IF NOT EXISTS objetivo_fuentes (
    convocatoria_id BIGINT   NOT NULL REFERENCES convocatorias(id)    ON DELETE CASCADE,
    chunk_id        BIGINT   NOT NULL REFERENCES documento_chunks(id) ON DELETE CASCADE,
    orden           SMALLINT NOT NULL,              -- orden de la cita (1, 2, ...)
    PRIMARY KEY (convocatoria_id, chunk_id)
);

-- Sin él, cada borrado de fragmentos en cascada recorre la tabla entera.
CREATE INDEX IF NOT EXISTS idx_objetivo_fuentes_chunk ON objetivo_fuentes (chunk_id);

-- =============================================================================
-- 5. scoring_results — Historial de cálculos de scoring V1-V9
-- =============================================================================
CREATE TABLE IF NOT EXISTS scoring_results (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    convocatoria_id  BIGINT NOT NULL REFERENCES convocatorias(id),
    v1_tramitacion_estandarizada SMALLINT CHECK (v1_tramitacion_estandarizada BETWEEN 1 AND 5),
    v2_volumen       SMALLINT CHECK (v2_volumen       BETWEEN 1 AND 5),
    v3_cuantia       SMALLINT CHECK (v3_cuantia       BETWEEN 1 AND 5),
    v4_intermediarios SMALLINT CHECK (v4_intermediarios BETWEEN 1 AND 5),
    v5_presupuesto_recurrente SMALLINT CHECK (v5_presupuesto_recurrente BETWEEN 1 AND 5),
    v6_cultura_gestion SMALLINT CHECK (v6_cultura_gestion BETWEEN 1 AND 5),
    v7_req_tecnicos  SMALLINT CHECK (v7_req_tecnicos  BETWEEN 1 AND 5),
    v8_plazo_cobro   SMALLINT CHECK (v8_plazo_cobro   BETWEEN 1 AND 5),
    v9_historial     SMALLINT CHECK (v9_historial     BETWEEN 1 AND 5),
    score_raw        NUMERIC(8, 2),
    score_pct        NUMERIC(5, 2),
    nivel_asignado   TEXT CHECK (nivel_asignado IN
                         ('azul', 'oportunidad', 'revisar', 'descartar')),
    pesos_snapshot   JSONB NOT NULL,
    justificaciones  JSONB,
    es_vigente       BOOLEAN NOT NULL DEFAULT TRUE,

    -- V9 se resuelve aparte de la ingesta (llamadas HTTP a BDNS): al insertar,
    -- v9_historial es provisional (=1) y v9_estado indica si falta resolverlo.
    -- resolverHistorial.py completa la fila (mismo id, no una nueva versión) y
    -- pasa v9_estado a 'calculado'. Ver migrations/007_historial_v9_desacoplado.sql.
    v9_estado        TEXT NOT NULL DEFAULT 'pendiente'
                         CHECK (v9_estado IN ('pendiente', 'calculado', 'sin_organo', 'error')),
    v9_intentos      SMALLINT NOT NULL DEFAULT 0,

    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Solo el scoring vigente por convocatoria (el más reciente)
CREATE INDEX IF NOT EXISTS idx_scoring_vigente
    ON scoring_results (convocatoria_id)
    WHERE es_vigente = TRUE;

-- Cola de resolverHistorial.py: vigentes con V9 aún sin resolver o a reintentar
CREATE INDEX IF NOT EXISTS idx_scoring_v9_pendiente
    ON scoring_results (created_at)
    WHERE es_vigente = TRUE AND v9_estado IN ('pendiente', 'error');

-- =============================================================================
-- 5b. historial_cache — Historial BDNS cacheado por organismo + título
--     normalizado (sin año), para no repetir la búsqueda entre ediciones
--     sucesivas del mismo programa ni entre convocatorias del mismo emisor.
-- =============================================================================
CREATE TABLE IF NOT EXISTS historial_cache (
    id                  SERIAL PRIMARY KEY,
    organo_id           INTEGER NOT NULL REFERENCES organos(id),
    titulo_normalizado  TEXT NOT NULL,
    n_similares         INTEGER NOT NULL DEFAULT 0,
    anios_publicacion   INTEGER[] NOT NULL DEFAULT '{}',
    tasa_ejecucion      NUMERIC(6, 2),
    calculado_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (organo_id, titulo_normalizado)
);

-- =============================================================================
-- 6. feedback — Valoraciones del equipo sobre scorings
-- =============================================================================
CREATE TABLE IF NOT EXISTS feedback (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    scoring_id     UUID NOT NULL REFERENCES scoring_results(id),
    usuario        TEXT NOT NULL,
    valoracion     TEXT NOT NULL CHECK (valoracion IN
                       ('correcto', 'demasiado_alto', 'demasiado_bajo')),
    nivel_sugerido TEXT,
    nota           TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- =============================================================================
-- 7. scoring_config — Versiones de pesos y umbrales
-- =============================================================================
CREATE TABLE IF NOT EXISTS scoring_config (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    version       INTEGER NOT NULL,
    pesos         JSONB NOT NULL,
    umbrales      JSONB NOT NULL,
    activa        BOOLEAN NOT NULL DEFAULT FALSE,
    propuesta_por TEXT,
    aprobada_por  TEXT,
    aprobada_at   TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Solo puede haber una configuración activa al mismo tiempo
CREATE UNIQUE INDEX IF NOT EXISTS idx_config_activa
    ON scoring_config (activa)
    WHERE activa = TRUE;

-- =============================================================================
-- 8. learning_runs — Historial de reentrenamientos del motor de aprendizaje
-- =============================================================================
CREATE TABLE IF NOT EXISTS learning_runs (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tipo                 TEXT NOT NULL CHECK (tipo IN ('loop_a', 'loop_b', 'ambos')),
    n_muestras           INTEGER,
    pesos_anteriores     JSONB,
    pesos_sugeridos      JSONB,
    umbrales_anteriores  JSONB,
    umbrales_sugeridos   JSONB,
    estado               TEXT NOT NULL DEFAULT 'pendiente'
                             CHECK (estado IN ('pendiente', 'aprobado', 'rechazado')),
    metricas             JSONB,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- =============================================================================
-- 8b. convocatoria_estandarizacion — Ficha JSON estandarizada por convocatoria
--     (núcleo de matching), generada con un LLM por estandarizarConvocatorias.py
--     a partir de documento_chunks. Añadido por migrations/009. Mantener
--     sincronizado.
-- =============================================================================
CREATE TABLE IF NOT EXISTS convocatoria_estandarizacion (
    convocatoria_id      BIGINT PRIMARY KEY
                             REFERENCES convocatorias(id) ON DELETE CASCADE,
    datos                JSONB,                 -- NULL si el primer intento falló
    schema_version       TEXT NOT NULL,
    version_prompt       TEXT NOT NULL,
    modelo               TEXT NOT NULL,
    hash_texto           TEXT NOT NULL,
    estado               TEXT NOT NULL CHECK (estado IN ('ok', 'revision', 'error')),
    error                TEXT,
    documentos_usados    INTEGER[] NOT NULL DEFAULT '{}',
    caracteres_enviados  INTEGER,
    tokens_entrada       INTEGER,
    tokens_salida        INTEGER,
    coste                NUMERIC(12, 6),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_conv_estand_estado
    ON convocatoria_estandarizacion (estado);
CREATE INDEX IF NOT EXISTS idx_conv_estand_versiones
    ON convocatoria_estandarizacion (schema_version, version_prompt);

-- =============================================================================
-- 8b2. convocatoria_procedimiento — Sugerencia de procedimiento de la
--      plataforma IDR por convocatoria: probabilidad de cada procedimiento
--      (suman 1), el más probable y su confianza. La escribe solo
--      sugerirProcedimiento.py (typesafe/jev-1.13, OpenRouter). Ids de la
--      base de la plataforma, sin FK. Añadido por migrations/018. Mantener
--      sincronizado.
-- =============================================================================
CREATE TABLE IF NOT EXISTS convocatoria_procedimiento (
    convocatoria_id   BIGINT PRIMARY KEY
                          REFERENCES convocatorias(id) ON DELETE CASCADE,
    procedimiento_id  UUID NOT NULL,
    confianza         NUMERIC(5, 4) NOT NULL
                          CONSTRAINT convocatoria_procedimiento_confianza_check
                          CHECK (confianza BETWEEN 0 AND 1),
    probabilidades    JSONB NOT NULL,       -- {"<uuid>": probabilidad, ...}
    huella            TEXT NOT NULL,        -- sha256 de la entrada del modelo
    version           TEXT NOT NULL,
    tokens_entrada    INTEGER,
    coste             NUMERIC(12, 6),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_conv_proc_procedimiento
    ON convocatoria_procedimiento (procedimiento_id);

-- =============================================================================
-- 8c. errores_procesamiento — Una fila por error del robot (ingesta,
--     persistencia, scoring, embedding, cierre, historial V9 y documentos).
--     La escribe keywords/registro_errores.py y la consume
--     reprocesarErrores.py. documento_id sin FK a propósito: el error tiene
--     que seguir identificando un documento ya borrado para descartarlo.
--     Añadido por migrations/010. Mantener sincronizado.
-- =============================================================================
CREATE TABLE IF NOT EXISTS errores_procesamiento (
    id                     BIGSERIAL PRIMARY KEY,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ejecucion_id           UUID NOT NULL,
    tarea                  TEXT NOT NULL,
    etapa                  TEXT NOT NULL
                               CHECK (etapa IN ('listado', 'descarga', 'upsert', 'scoring',
                                                'embedding', 'cierre', 'historial_v9',
                                                'documento', 'bloque', 'resumen',
                                                'objetivo', 'anuncio', 'procedimiento')),
                               -- 'bloque': 012 · 'resumen': 013 · 'objetivo': 016 · 'anuncio': 017
                               -- 'procedimiento': 018
    codigo_bdns            TEXT,
    convocatoria_id        BIGINT REFERENCES convocatorias(id) ON DELETE SET NULL,
    documento_id           INTEGER,
    tipo_error             TEXT NOT NULL,
    http_status            INTEGER,
    mensaje                TEXT NOT NULL,
    traza                  TEXT,
    contexto               JSONB NOT NULL DEFAULT '{}',
    estado                 TEXT NOT NULL DEFAULT 'pendiente'
                               CHECK (estado IN ('pendiente', 'resuelto', 'descartado')),
    cerrado_at             TIMESTAMPTZ,
    cerrado_por_ejecucion  UUID
);

CREATE INDEX IF NOT EXISTS idx_errores_pendientes_codigo
    ON errores_procesamiento (codigo_bdns, created_at)
    WHERE estado = 'pendiente';
CREATE INDEX IF NOT EXISTS idx_errores_documento_pendiente
    ON errores_procesamiento (documento_id)
    WHERE etapa = 'documento' AND estado = 'pendiente';
CREATE INDEX IF NOT EXISTS idx_errores_ejecucion
    ON errores_procesamiento (ejecucion_id);
CREATE INDEX IF NOT EXISTS idx_errores_etapa
    ON errores_procesamiento (etapa, created_at);

-- =============================================================================
-- 9. Trigger: actualización automática de updated_at en convocatorias
-- =============================================================================
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_conv_updated_at ON convocatorias;
CREATE TRIGGER trg_conv_updated_at
    BEFORE UPDATE ON convocatorias
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- =============================================================================
-- 10. Configuración inicial de scoring (versión v1)
--     Pesos y umbrales por defecto definidos en CLAUDE.md
-- =============================================================================
INSERT INTO scoring_config (version, pesos, umbrales, activa, propuesta_por)
VALUES (
    1,
    '{
        "v1_tramitacion_estandarizada": 1.0,
        "v2_volumen":                   1.2,
        "v3_cuantia":                   1.0,
        "v4_intermediarios":            1.4,
        "v5_presupuesto_recurrente":    1.1,
        "v6_cultura_gestion":           1.1,
        "v7_req_tecnicos":              1.3,
        "v8_plazo_cobro":               1.4,
        "v9_historial":                 1.3
    }',
    '{
        "azul":        80,
        "oportunidad": 65,
        "revisar":     50
    }',
    TRUE,
    'sistema'
)
ON CONFLICT DO NOTHING;

-- =============================================================================
-- Verificación final
-- =============================================================================
DO $$
DECLARE
    v_tablas  INTEGER;
    v_indices INTEGER;
BEGIN
    SELECT COUNT(*) INTO v_tablas
    FROM information_schema.tables
    WHERE table_schema = 'public'
      AND table_name IN (
          'organos', 'catalogo_items', 'convocatorias', 'documentos',
          'scoring_results', 'feedback', 'scoring_config', 'learning_runs',
          'historial_cache', 'convocatoria_estandarizacion', 'errores_procesamiento',
          'convocatoria_procedimiento'
      );

    SELECT COUNT(*) INTO v_indices
    FROM pg_indexes
    WHERE schemaname = 'public'
      AND tablename IN (
          'organos', 'catalogo_items', 'convocatorias', 'documentos',
          'scoring_results', 'scoring_config', 'historial_cache',
          'convocatoria_estandarizacion', 'errores_procesamiento',
          'convocatoria_procedimiento'
      );

    RAISE NOTICE '==============================================';
    RAISE NOTICE 'Esquema Océano Azul inicializado correctamente';
    RAISE NOTICE 'Tablas creadas : %/12', v_tablas;
    RAISE NOTICE 'Índices creados: %', v_indices;
    RAISE NOTICE '==============================================';
END;
$$;
