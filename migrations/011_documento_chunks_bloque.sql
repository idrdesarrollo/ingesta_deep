-- =============================================================================
-- Migración 011: bloque de la ficha en cada fragmento (documento_chunks.bloque)
--
-- Aplicada: 05/11/2026 en la base de ingesta (80.392 fragmentos, todos con
--           bloque NULL; máximo id 154940).
--
-- Motivo: F-101 (fase 2) pide búsqueda por significado restringida a una
--         sección de las bases (p. ej. criterios de valoración). La columna
--         `seccion` no sirve para filtrar: guarda los primeros 80 caracteres
--         de la última línea que casa con un regex laxo (citas de leyes,
--         elementos de lista, 23.836 valores distintos). Se añade una
--         clasificación cerrada, alineada con la ficha v2
--         (keywords/ficha_estandarizada.py):
--
--           objeto               -> finalidad, ambito_geografico, sector, lineas
--           beneficiarios        -> beneficiarios, criterios_elegibilidad, unidad_familiar
--           gastos               -> gastos
--           cuantia              -> cuantia, presupuesto
--           criterios_valoracion -> procedimiento_concesion.criterios_valoracion
--           procedimiento        -> procedimiento_concesion (resto), recursos
--           plazos_presentacion  -> plazos, presentacion, documentacion
--           pago                 -> pago
--           justificacion        -> justificacion_requerida
--           compatibilidad       -> compatibilidad
--           obligaciones         -> obligaciones_post_concesion
--           reintegro            -> incumplimientos_reintegro
--           publicidad           -> publicidad
--           otro                 -> normativa, fiscalidad, datos personales, anexos/formularios
--
--         - bloque NULL = sin clasificar (todas las filas al aplicar la migración).
--         - bloque_origen: cómo se asignó ('titulo' | 'embedding' | 'llm').
--         - bloque_version: versión del clasificador que lo asignó. Permite
--           recalcular solo lo desfasado (WHERE bloque_version IS DISTINCT FROM
--           '<actual>') cuando cambian las reglas o el catálogo (criterio 4 de
--           F-101). Al reprocesar un documento sus fragmentos se reinsertan y
--           el bloque se calcula de nuevo en la ingesta.
--         - Cambiar el catálogo de bloques exige una migración (CHECK).
--         - Índice (bloque, convocatoria_id): sirve al filtro global por bloque
--           y al filtro bloque + convocatoria. Para la búsqueda vectorial con
--           filtro, en pgvector 0.8: SET hnsw.iterative_scan = relaxed_order.
--
--         Solo añade columnas nullable, una restricción y un índice; no
--         reescribe filas ni toca seccion, texto ni embedding.
--
-- Ejecutar: psql -U postgres -d oceano_azul -f migrations/011_documento_chunks_bloque.sql
-- Antes:    backup -> pg_dump -U postgres oceano_azul > backup.sql
-- Orden:    migración ANTES del código que escriba bloque (ingest_documentos.py
--           o el backfill). Sin código nuevo, la columna queda NULL y nada cambia.
-- Vuelta atrás:
--           DROP INDEX IF EXISTS idx_chunks_bloque;
--           ALTER TABLE documento_chunks
--               DROP COLUMN IF EXISTS bloque_version,
--               DROP COLUMN IF EXISTS bloque_origen,
--               DROP COLUMN IF EXISTS bloque;
-- Nota:     re-ejecutable (IF NOT EXISTS). La tabla venía de oceano-data y
--           schema_init.sql no la definía: desde esta migración incluye su
--           DDL completa, con estas columnas.
-- =============================================================================

BEGIN;

-- 1. Columnas
ALTER TABLE documento_chunks
    ADD COLUMN IF NOT EXISTS bloque         TEXT,
    ADD COLUMN IF NOT EXISTS bloque_origen  TEXT,
    ADD COLUMN IF NOT EXISTS bloque_version TEXT;

-- 2. Catálogo cerrado (NULL permitido)
ALTER TABLE documento_chunks DROP CONSTRAINT IF EXISTS chk_chunks_bloque;
ALTER TABLE documento_chunks ADD CONSTRAINT chk_chunks_bloque CHECK (
    bloque IN ('objeto', 'beneficiarios', 'gastos', 'cuantia', 'criterios_valoracion',
               'procedimiento', 'plazos_presentacion', 'pago', 'justificacion',
               'compatibilidad', 'obligaciones', 'reintegro', 'publicidad', 'otro'));

ALTER TABLE documento_chunks DROP CONSTRAINT IF EXISTS chk_chunks_bloque_origen;
ALTER TABLE documento_chunks ADD CONSTRAINT chk_chunks_bloque_origen CHECK (
    bloque_origen IN ('titulo', 'embedding', 'llm')
    AND (bloque_origen IS NULL) = (bloque IS NULL));

-- 3. Índice para el filtro por bloque (y bloque + convocatoria)
CREATE INDEX IF NOT EXISTS idx_chunks_bloque
    ON documento_chunks (bloque, convocatoria_id)
    WHERE bloque IS NOT NULL;

-- 4. Verificación
DO $$
DECLARE
    v_columnas INTEGER;
    v_checks   INTEGER;
    v_indice   BOOLEAN;
BEGIN
    SELECT COUNT(*) INTO v_columnas
    FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'documento_chunks'
      AND column_name IN ('bloque', 'bloque_origen', 'bloque_version')
      AND is_nullable = 'YES';

    SELECT COUNT(*) INTO v_checks
    FROM pg_constraint
    WHERE conrelid = 'public.documento_chunks'::regclass
      AND conname IN ('chk_chunks_bloque', 'chk_chunks_bloque_origen');

    SELECT EXISTS (
        SELECT 1 FROM pg_indexes
        WHERE schemaname = 'public' AND tablename = 'documento_chunks'
          AND indexname = 'idx_chunks_bloque'
    ) INTO v_indice;

    IF v_columnas = 3 AND v_checks = 2 AND v_indice THEN
        RAISE NOTICE 'OK — documento_chunks con bloque, bloque_origen, bloque_version, 2 CHECK e idx_chunks_bloque';
    ELSE
        RAISE EXCEPTION 'ERROR — migración 011 incompleta (columnas: %/3, checks: %/2, índice: %)',
            v_columnas, v_checks, v_indice;
    END IF;
END;
$$;

COMMIT;
