-- =============================================================================
-- Migración 015: objetivo de las convocatorias nuevas, con sus fuentes
--
-- Motivo: cambio OpenSpec resumen-titulo-convocatorias. Junto al título y el
--         resumen (013), resumirConvocatorias.py guarda el objetivo de la
--         convocatoria: su finalidad según las bases, en la misma llamada al
--         LLM local. Sale SOLO de los fragmentos de las bases, nunca de los
--         datos de BDNS, y con los fragmentos que lo justifican.
--
--         - objetivo:         texto (hasta 500 caracteres; keywords/resumen.py).
--         - objetivo_fuentes: ids de documento_chunks que cita el modelo
--                             (sin FK: es un array; si los fragmentos se
--                             vuelven a trocear, los ids dejan de existir).
--         - chk_conv_objetivo: los dos a la vez o ninguno, con al menos una
--                             fuente, y solo con título (se escriben en el
--                             mismo UPDATE que el resumen, una sola vez).
--           Una convocatoria sin bases, o cuyas bases no dicen la finalidad,
--           tiene título y resumen pero objetivo NULL.
--
--         Solo añade columnas; no toca filas (a 2026-11-17 no hay ninguna
--         convocatoria con título).
--
-- Ejecutar: psql -U postgres -d oceano_azul -f migrations/015_convocatorias_objetivo.sql
-- Antes:    backup -> pg_dump -U postgres oceano_azul > backup.sql
-- Orden:    migración ANTES de ejecutar resumirConvocatorias.py con este
--           código: sin ella el UPDATE falla (columna inexistente). La carga
--           (datBBDD) no usa estas columnas.
-- Vuelta atrás:
--           ALTER TABLE convocatorias DROP CONSTRAINT chk_conv_objetivo,
--               DROP COLUMN objetivo, DROP COLUMN objetivo_fuentes;
-- Nota:     re-ejecutable.
-- =============================================================================

BEGIN;

-- 1. Columnas
ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS objetivo         TEXT;
ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS objetivo_fuentes BIGINT[];

-- 2. Coherencia
ALTER TABLE convocatorias DROP CONSTRAINT IF EXISTS chk_conv_objetivo;
ALTER TABLE convocatorias ADD CONSTRAINT chk_conv_objetivo CHECK (
    (objetivo IS NULL) = (objetivo_fuentes IS NULL)
    AND (objetivo IS NULL OR (titulo IS NOT NULL AND cardinality(objetivo_fuentes) >= 1)));

COMMENT ON COLUMN convocatorias.objetivo IS
    'Finalidad de la convocatoria según sus bases, generada con un LLM local (resumirConvocatorias.py) una sola vez. NULL sin bases o sin cita.';
COMMENT ON COLUMN convocatorias.objetivo_fuentes IS
    'Ids de documento_chunks que justifican el objetivo (citados por el LLM). Sin FK.';

-- 3. Verificación
DO $$
DECLARE
    v_cols INTEGER;
    v_check BOOLEAN;
BEGIN
    SELECT count(*) INTO v_cols
    FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'convocatorias'
      AND column_name IN ('objetivo', 'objetivo_fuentes');

    SELECT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'public.convocatorias'::regclass
                     AND conname = 'chk_conv_objetivo') INTO v_check;

    IF v_cols = 2 AND v_check THEN
        RAISE NOTICE 'OK — convocatorias tiene objetivo, objetivo_fuentes y chk_conv_objetivo';
    ELSE
        RAISE EXCEPTION 'ERROR — migración 015 incompleta (columnas: %, check: %)', v_cols, v_check;
    END IF;
END;
$$;

COMMIT;
