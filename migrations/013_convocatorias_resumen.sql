-- =============================================================================
-- Migración 013: título y resumen de las convocatorias nuevas
--
-- Motivo: el listado del dashboard solo tiene el título oficial de BDNS
--         (convocatorias.descripcion), largo y administrativo. La tarea
--         resumirConvocatorias.py (paso diario de ejecutar_ingesta.bat)
--         genera con un LLM local (Ollama) un título corto y un resumen de
--         2-3 frases de cada convocatoria nueva, una sola vez.
--
--         - titulo / resumen / resumen_version: columnas en convocatorias
--           (no tabla aparte): el UPSERT de datBBDD.py lista sus columnas y
--           no las toca. Las tres vacías o las tres rellenas (CHECK).
--         - resumen_version: prompt + modelo que las generó (keywords/resumen.py).
--         - etapa 'resumen' en errores_procesamiento: fallos de una
--           convocatoria al resumirla. Los cierra Ejecucion.resolver_resumenes().
--         - No rellena nada: las convocatorias existentes quedan en NULL y
--           la tarea solo resume las que entran desde su --desde.
--         - Al guardar el resumen, trg_conv_updated_at cambia updated_at.
--
--         Columnas sin DEFAULT: el ADD COLUMN no reescribe la tabla.
--
-- Ejecutar: psql -U postgres -d oceano_azul -f migrations/013_convocatorias_resumen.sql
-- Antes:    backup -> pg_dump -U postgres oceano_azul > backup.sql
-- Orden:    migración ANTES de resumirConvocatorias.py (también del --ensayo:
--           la selección lee titulo).
-- Vuelta atrás (quitar antes el paso de ejecutar_ingesta.bat):
--           ALTER TABLE convocatorias DROP CONSTRAINT chk_conv_resumen,
--               DROP COLUMN titulo, DROP COLUMN resumen, DROP COLUMN resumen_version;
--           y, solo si no hay filas con etapa 'resumen':
--           ALTER TABLE errores_procesamiento DROP CONSTRAINT errores_procesamiento_etapa_check;
--           ALTER TABLE errores_procesamiento ADD CONSTRAINT errores_procesamiento_etapa_check
--               CHECK (etapa IN ('listado', 'descarga', 'upsert', 'scoring', 'embedding',
--                                'cierre', 'historial_v9', 'documento', 'bloque'));
-- Nota:     re-ejecutable.
-- =============================================================================

BEGIN;

-- 1. Columnas
ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS titulo          TEXT;
ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS resumen         TEXT;
ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS resumen_version TEXT;

-- 2. Las tres vacías o las tres rellenas
ALTER TABLE convocatorias DROP CONSTRAINT IF EXISTS chk_conv_resumen;
ALTER TABLE convocatorias ADD CONSTRAINT chk_conv_resumen CHECK (
    (titulo IS NULL) = (resumen IS NULL) AND (titulo IS NULL) = (resumen_version IS NULL));

-- 3. CHECK de etapa con 'resumen'
ALTER TABLE errores_procesamiento DROP CONSTRAINT IF EXISTS errores_procesamiento_etapa_check;
ALTER TABLE errores_procesamiento ADD CONSTRAINT errores_procesamiento_etapa_check CHECK (
    etapa IN ('listado', 'descarga', 'upsert', 'scoring', 'embedding', 'cierre',
              'historial_v9', 'documento', 'bloque', 'resumen'));

-- 4. Verificación
DO $$
DECLARE
    v_columnas INTEGER;
    v_check    BOOLEAN;
    v_etapa    TEXT;
BEGIN
    SELECT count(*) INTO v_columnas
    FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'convocatorias'
      AND column_name IN ('titulo', 'resumen', 'resumen_version');

    SELECT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.convocatorias'::regclass AND conname = 'chk_conv_resumen'
    ) INTO v_check;

    SELECT pg_get_constraintdef(oid) INTO v_etapa
    FROM pg_constraint
    WHERE conrelid = 'public.errores_procesamiento'::regclass
      AND conname = 'errores_procesamiento_etapa_check';

    IF v_columnas = 3 AND v_check AND v_etapa LIKE '%''resumen''%' AND v_etapa LIKE '%''bloque''%' THEN
        RAISE NOTICE 'OK — convocatorias con titulo, resumen, resumen_version y chk_conv_resumen; etapa resumen';
    ELSE
        RAISE EXCEPTION 'ERROR — migración 013 incompleta (columnas: %, check: %, etapa: %)',
            v_columnas, v_check, v_etapa;
    END IF;
END;
$$;

COMMIT;
