-- =============================================================================
-- Migración 017: revisión de convocatorias en BDNS, anuncios, huella del
--                resumen y fuentes del objetivo con clave foránea
--
-- Motivo: cambio OpenSpec revision-bdns-y-anuncios (design.md D1-D12).
--
--   1. convocatorias.bdns_hash: sha256 del último detalle de BDNS procesado
--      por completo (D1, D2). La escribe datBBDD al final de cada lote; el
--      UPSERT la vacía. Con la huella igual, la carga no reescribe nada (D3).
--   2. convocatorias.revisada_at: última vez que se pidió a BDNS (D4). Marca
--      la cadencia de updateInfo.py (D7). NULL = nunca revisada.
--   3. anuncios: los anuncios que BDNS asocia a cada convocatoria (extractos
--      en diarios oficiales), con su texto en HTML y en texto plano (D6).
--   4. etapa 'anuncio' en errores_procesamiento (D9): fallos al guardar los
--      anuncios. Reprocesable, como upsert.
--   5. convocatorias.resumen_huella: huella de los datos clave con los que se
--      generó el título, el resumen y el objetivo (D11). La rellena
--      resumirConvocatorias.py (siembra incluida): la expresión vive solo en
--      keywords/resumen.py, por eso aquí no se calcula.
--   6. objetivo_fuentes pasa de columna BIGINT[] a tabla con claves foráneas
--      ON DELETE CASCADE (D12): al borrar un documento (y sus fragmentos), el
--      objetivo deja de citar fragmentos que ya no existen. Se copian las citas
--      actuales (las de fragmentos que existen, en su orden), se quita la
--      columna y chk_conv_objetivo se rehace sin la parte de las fuentes (un
--      CHECK no puede mirar otra tabla).
--
-- Ejecutar: psql -h <DB_HOST> -p <DB_PORT> -U <DB_USER> -d <DB_NAME> -f migrations/017_revision_bdns_anuncios.sql (valores de .env)
-- Antes:    backup -> backup_oceano_azul.bat (pg_dump de la base de .env)
-- Orden:    a la vez que el código nuevo, sin que corra ejecutar_ingesta.bat
--           entre medias: sin las columnas nuevas falla el UPSERT nuevo, y sin
--           la columna objetivo_fuentes falla el resumirConvocatorias.py
--           anterior.
-- Vuelta atrás (y revertir el código: el anterior necesita la columna objetivo_fuentes):
--           ALTER TABLE convocatorias ADD COLUMN objetivo_fuentes BIGINT[];
--           UPDATE convocatorias c SET objetivo_fuentes = f.ids
--             FROM (SELECT convocatoria_id, array_agg(chunk_id ORDER BY orden) AS ids
--                   FROM objetivo_fuentes GROUP BY convocatoria_id) f
--            WHERE c.id = f.convocatoria_id;
--           restaurar chk_conv_objetivo como en 016 (un objetivo 'bases' sin
--             fuentes lo rechaza: pasarlo antes a 'bdns' o quitarle el objetivo);
--           DROP TABLE objetivo_fuentes;
--           DROP TABLE anuncios;
--           ALTER TABLE convocatorias DROP COLUMN bdns_hash, DROP COLUMN revisada_at,
--                                     DROP COLUMN resumen_huella;
--           restaurar el CHECK de etapa de 016, solo si no hay filas con etapa 'anuncio'.
-- Nota:     re-ejecutable. Toca filas: copia las citas del objetivo a la tabla
--           nueva (250 de 174 convocatorias a 2026-11-24, todas válidas).
-- =============================================================================

BEGIN;

-- 1-2. Huella de BDNS y fecha de revisión
ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS bdns_hash   TEXT;
ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS revisada_at TIMESTAMPTZ;

COMMENT ON COLUMN convocatorias.bdns_hash IS
    'sha256 del último detalle de BDNS procesado por completo (sin advertencia, claves ordenadas). El UPSERT la vacía; NULL = procesar entera la próxima vez.';
COMMENT ON COLUMN convocatorias.revisada_at IS
    'Última vez que se pidió su detalle a BDNS (cadencia de updateInfo.py). NULL = nunca revisada.';

-- 3. Anuncios
CREATE TABLE IF NOT EXISTS anuncios (
    convocatoria_id   BIGINT NOT NULL REFERENCES convocatorias(id) ON DELETE CASCADE,
    num_anuncio       BIGINT NOT NULL,
    titulo            TEXT,
    titulo_leng       TEXT,
    texto_html        TEXT,
    texto             TEXT,
    texto_leng        TEXT,
    url               TEXT,
    cve               TEXT,
    diario_oficial    TEXT,
    fecha_publicacion DATE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (convocatoria_id, num_anuncio)
);

CREATE INDEX IF NOT EXISTS idx_anuncios_fts ON anuncios USING GIN (
    to_tsvector('spanish', COALESCE(titulo, '') || ' ' || COALESCE(texto, '')));

COMMENT ON TABLE anuncios IS
    'Anuncios de BDNS de cada convocatoria (lista anuncios del detalle). La escribe datBBDD._guardar_anuncios; texto = texto_html en texto plano.';

-- 4. CHECK de etapa con 'anuncio' (conserva las de 016)
ALTER TABLE errores_procesamiento DROP CONSTRAINT IF EXISTS errores_procesamiento_etapa_check;
ALTER TABLE errores_procesamiento ADD CONSTRAINT errores_procesamiento_etapa_check CHECK (
    etapa IN ('listado', 'descarga', 'upsert', 'scoring', 'embedding', 'cierre',
              'historial_v9', 'documento', 'bloque', 'resumen', 'objetivo', 'anuncio'));

-- 5. Huella del resumen
ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS resumen_huella TEXT;

COMMENT ON COLUMN convocatorias.resumen_huella IS
    'Huella (keywords/resumen.SQL_HUELLA) de los datos clave con los que se generaron titulo, resumen y objetivo. Si cambia, resumirConvocatorias.py los rehace.';

-- 6. Fuentes del objetivo: de columna a tabla
CREATE TABLE IF NOT EXISTS objetivo_fuentes (
    convocatoria_id BIGINT   NOT NULL REFERENCES convocatorias(id)    ON DELETE CASCADE,
    chunk_id        BIGINT   NOT NULL REFERENCES documento_chunks(id) ON DELETE CASCADE,
    orden           SMALLINT NOT NULL,                  -- orden de la cita (1, 2, ...)
    PRIMARY KEY (convocatoria_id, chunk_id)
);

-- Sin él, cada borrado de fragmentos en cascada recorre la tabla entera.
CREATE INDEX IF NOT EXISTS idx_objetivo_fuentes_chunk ON objetivo_fuentes (chunk_id);

COMMENT ON TABLE objetivo_fuentes IS
    'Fragmentos de documento_chunks que cita el objetivo de una convocatoria (origen bases). La escribe resumirConvocatorias.py. Sustituye a la columna convocatorias.objetivo_fuentes (017).';

-- Copia de las citas y borrado de la columna, solo si la columna sigue ahí
-- (re-ejecutable: la segunda vez no hace nada).
DO $$
DECLARE
    v_validas  INTEGER;
    v_copiadas INTEGER;
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'convocatorias'
                 AND column_name = 'objetivo_fuentes') THEN
        -- Citas válidas: de fragmentos que existen; una por (convocatoria, fragmento).
        EXECUTE $q$
            SELECT count(DISTINCT (c.id, f.chunk_id))
            FROM convocatorias c
            CROSS JOIN LATERAL unnest(c.objetivo_fuentes) WITH ORDINALITY AS f(chunk_id, orden)
            JOIN documento_chunks dc ON dc.id = f.chunk_id
        $q$ INTO v_validas;

        EXECUTE $q$
            INSERT INTO objetivo_fuentes (convocatoria_id, chunk_id, orden)
            SELECT DISTINCT ON (c.id, f.chunk_id) c.id, f.chunk_id, f.orden
            FROM convocatorias c
            CROSS JOIN LATERAL unnest(c.objetivo_fuentes) WITH ORDINALITY AS f(chunk_id, orden)
            JOIN documento_chunks dc ON dc.id = f.chunk_id
            ORDER BY c.id, f.chunk_id, f.orden
            ON CONFLICT (convocatoria_id, chunk_id) DO NOTHING
        $q$;

        SELECT count(*) INTO v_copiadas FROM objetivo_fuentes;
        IF v_copiadas <> v_validas THEN
            RAISE EXCEPTION 'ERROR — objetivo_fuentes: % filas copiadas, % citas válidas',
                v_copiadas, v_validas;
        END IF;
        RAISE NOTICE 'objetivo_fuentes: % citas copiadas', v_copiadas;

        -- El CHECK de 016 usa la columna: fuera antes de quitarla.
        ALTER TABLE convocatorias DROP CONSTRAINT IF EXISTS chk_conv_objetivo;
        ALTER TABLE convocatorias DROP COLUMN objetivo_fuentes;
    END IF;
END;
$$;

-- Coherencia del objetivo sin la parte de las fuentes (sustituye al de 016)
ALTER TABLE convocatorias DROP CONSTRAINT IF EXISTS chk_conv_objetivo;
ALTER TABLE convocatorias ADD CONSTRAINT chk_conv_objetivo CHECK (
    (objetivo IS NULL) = (objetivo_origen IS NULL)
    AND (objetivo IS NULL OR titulo IS NOT NULL)
    AND (objetivo_origen IS NULL OR objetivo_origen IN ('bases', 'bdns')));

COMMENT ON COLUMN convocatorias.objetivo_origen IS
    'De dónde sale el objetivo: bases (citado en la tabla objetivo_fuentes) o bdns (título oficial y finalidad de BDNS; se rehace con las bases cuando aparecen). NULL sin objetivo.';

-- 7. Verificación
DO $$
DECLARE
    v_columnas   INTEGER;
    v_vieja      BOOLEAN;
    v_anuncios   BOOLEAN;
    v_fts        BOOLEAN;
    v_fuentes    BOOLEAN;
    v_idx_chunk  BOOLEAN;
    v_check      TEXT;
    v_etapa      TEXT;
BEGIN
    SELECT count(*) INTO v_columnas FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'convocatorias'
      AND column_name IN ('bdns_hash', 'revisada_at', 'resumen_huella');
    SELECT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'convocatorias'
                     AND column_name = 'objetivo_fuentes') INTO v_vieja;
    SELECT to_regclass('public.anuncios') IS NOT NULL INTO v_anuncios;
    SELECT to_regclass('public.idx_anuncios_fts') IS NOT NULL INTO v_fts;
    SELECT to_regclass('public.objetivo_fuentes') IS NOT NULL INTO v_fuentes;
    SELECT to_regclass('public.idx_objetivo_fuentes_chunk') IS NOT NULL INTO v_idx_chunk;
    SELECT pg_get_constraintdef(oid) INTO v_check FROM pg_constraint
    WHERE conrelid = 'public.convocatorias'::regclass AND conname = 'chk_conv_objetivo';
    SELECT pg_get_constraintdef(oid) INTO v_etapa FROM pg_constraint
    WHERE conrelid = 'public.errores_procesamiento'::regclass
      AND conname = 'errores_procesamiento_etapa_check';

    IF v_columnas = 3 AND NOT v_vieja AND v_anuncios AND v_fts AND v_fuentes AND v_idx_chunk
       AND v_check IS NOT NULL AND v_check NOT LIKE '%objetivo_fuentes%'
       AND v_etapa LIKE '%''anuncio''%' AND v_etapa LIKE '%''objetivo''%'
       AND v_etapa LIKE '%''resumen''%' AND v_etapa LIKE '%''bloque''%' THEN
        RAISE NOTICE 'OK — bdns_hash, revisada_at, resumen_huella, anuncios, objetivo_fuentes y etapa anuncio';
    ELSE
        RAISE EXCEPTION 'ERROR — migración 017 incompleta (columnas: %/3, columna vieja: %, anuncios: %, fts: %, objetivo_fuentes: %, índice: %, check: %, etapa: %)',
            v_columnas, v_vieja, v_anuncios, v_fts, v_fuentes, v_idx_chunk, v_check, v_etapa;
    END IF;
END;
$$;

COMMIT;
