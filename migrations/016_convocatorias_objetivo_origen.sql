-- =============================================================================
-- Migración 016: origen del objetivo (bases o datos de BDNS) y etapa 'objetivo'
--
-- Motivo: cambio OpenSpec resumen-titulo-convocatorias (design.md §12). El
--         usuario quiere que toda convocatoria resumida tenga objetivo. Sin
--         bases (pendientes e indefinidas, que la ingesta no procesa, o
--         abiertas cuyos documentos aún no se han ingerido), el objetivo sale
--         del título oficial y la finalidad de BDNS y queda marcado. Cuando
--         aparecen las bases, resumirConvocatorias.py rehace SOLO el objetivo
--         con citas; el título y el resumen no cambian.
--
--         - objetivo_origen: 'bases' (citado: objetivo_fuentes con >= 1 id) o
--           'bdns' (de los datos de BDNS: objetivo_fuentes NULL). NULL sin
--           objetivo.
--         - chk_conv_objetivo: se rehace con el origen (sustituye al de 015).
--         - Filas ya guardadas con objetivo (todas citadas) -> 'bases'.
--         - etapa 'objetivo' en errores_procesamiento: fallos al completar el
--           objetivo. Aparte de 'resumen' porque esos se cierran en cuanto hay
--           título, y un fallo del objetivo se reintentaría cada día sin tope.
--           Los cierra Ejecucion.resolver_objetivos().
--
-- Ejecutar: psql -U postgres -d oceano_azul -f migrations/016_convocatorias_objetivo_origen.sql
-- Antes:    backup -> pg_dump -U postgres oceano_azul > backup.sql
-- Orden:    migración ANTES de ejecutar resumirConvocatorias.py con este
--           código: sin ella el UPDATE falla (columna inexistente).
-- Vuelta atrás (solo si no hay objetivos con origen 'bdns' ni errores 'objetivo'):
--           ALTER TABLE convocatorias DROP CONSTRAINT chk_conv_objetivo;
--           ALTER TABLE convocatorias DROP COLUMN objetivo_origen;
--           y volver a crear chk_conv_objetivo y el CHECK de etapa como en 015 y 013.
-- Nota:     re-ejecutable. Toca filas: solo pone 'bases' a las que ya tienen
--           objetivo (10 a 2026-11-17).
-- =============================================================================

BEGIN;

-- 1. Columna
ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS objetivo_origen TEXT;

-- 2. Filas existentes: todas las que tienen objetivo salieron de las bases, con cita
UPDATE convocatorias SET objetivo_origen = 'bases'
WHERE objetivo IS NOT NULL AND objetivo_origen IS NULL;

-- 3. Coherencia (sustituye al de 015)
ALTER TABLE convocatorias DROP CONSTRAINT IF EXISTS chk_conv_objetivo;
ALTER TABLE convocatorias ADD CONSTRAINT chk_conv_objetivo CHECK (
    (objetivo IS NULL) = (objetivo_origen IS NULL)
    AND (objetivo IS NULL OR titulo IS NOT NULL)
    AND (objetivo_origen IS NULL OR objetivo_origen IN ('bases', 'bdns'))
    AND (objetivo_origen IS DISTINCT FROM 'bases'
         OR (objetivo_fuentes IS NOT NULL AND cardinality(objetivo_fuentes) >= 1))
    AND (objetivo_origen = 'bases' OR objetivo_fuentes IS NULL));

COMMENT ON COLUMN convocatorias.objetivo_origen IS
    'De dónde sale el objetivo: bases (citado en objetivo_fuentes) o bdns (título oficial y finalidad de BDNS; se rehace con las bases cuando aparecen). NULL sin objetivo.';

-- 4. CHECK de etapa con 'objetivo'
ALTER TABLE errores_procesamiento DROP CONSTRAINT IF EXISTS errores_procesamiento_etapa_check;
ALTER TABLE errores_procesamiento ADD CONSTRAINT errores_procesamiento_etapa_check CHECK (
    etapa IN ('listado', 'descarga', 'upsert', 'scoring', 'embedding', 'cierre',
              'historial_v9', 'documento', 'bloque', 'resumen', 'objetivo'));

-- 5. Verificación
DO $$
DECLARE
    v_columna  BOOLEAN;
    v_check    BOOLEAN;
    v_etapa    TEXT;
    v_sin      INTEGER;
BEGIN
    SELECT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'convocatorias'
                     AND column_name = 'objetivo_origen') INTO v_columna;
    SELECT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'public.convocatorias'::regclass
                     AND conname = 'chk_conv_objetivo') INTO v_check;
    SELECT pg_get_constraintdef(oid) INTO v_etapa FROM pg_constraint
    WHERE conrelid = 'public.errores_procesamiento'::regclass
      AND conname = 'errores_procesamiento_etapa_check';
    SELECT count(*) INTO v_sin FROM convocatorias
    WHERE objetivo IS NOT NULL AND objetivo_origen IS NULL;

    IF v_columna AND v_check AND v_etapa LIKE '%''objetivo''%' AND v_etapa LIKE '%''resumen''%'
       AND v_sin = 0 THEN
        RAISE NOTICE 'OK — objetivo_origen, chk_conv_objetivo y etapa objetivo';
    ELSE
        RAISE EXCEPTION 'ERROR — migración 016 incompleta (columna: %, check: %, etapa: %, sin origen: %)',
            v_columna, v_check, v_etapa, v_sin;
    END IF;
END;
$$;

COMMIT;
