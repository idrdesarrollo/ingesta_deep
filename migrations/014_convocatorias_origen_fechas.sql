-- =============================================================================
-- Migración 014: origen de las fechas de plazo en convocatorias
--
-- Motivo: cambio OpenSpec fechas-plazos-en-texto (D4). Cuando BDNS no da la
--         fecha de inicio o de fin, keywords/resolucion_fechas.py la saca del
--         texto libre: a veces escrita tal cual, casi siempre calculada
--         (duración contada desde la recepción, hábiles × 1,4...). El usuario
--         final tiene que poder distinguir una fecha de BDNS de una calculada.
--
--         - fecha_inicio_origen / fecha_fin_origen:
--             'bdns'      campo estructurado de BDNS (manda siempre);
--             'texto'     fecha escrita tal cual en text_inicio / text_fin;
--             'calculada' duración, ordinal o «día siguiente»;
--             NULL        sin fecha (o fila aún sin rellenar).
--         - Las escriben datBBDD (UPSERT) y scripts/recalcular_plazos.py, que
--           además rellena las filas existentes (design.md, D6).
--         - Sin CHECK de coherencia fecha/origen: las filas existentes quedan
--           con el origen NULL hasta el relleno.
--
--         Solo añade columnas; no toca filas.
--         (013 es la del resumen, en la rama resumen-titulo-convocatorias.)
--
-- Ejecutar: psql -U postgres -d oceano_azul -f migrations/014_convocatorias_origen_fechas.sql
-- Antes:    backup -> pg_dump -U postgres oceano_azul > backup.sql
-- Orden:    migración ANTES de desplegar el código que la usa: sin ella el
--           UPSERT de la carga falla (columna inexistente).
-- Vuelta atrás:
--           ALTER TABLE convocatorias DROP COLUMN fecha_inicio_origen,
--                                     DROP COLUMN fecha_fin_origen;
-- Nota:     re-ejecutable.
-- =============================================================================

BEGIN;

-- 1. Columnas
ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS fecha_inicio_origen TEXT;
ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS fecha_fin_origen    TEXT;

-- 2. Valores admitidos
ALTER TABLE convocatorias DROP CONSTRAINT IF EXISTS convocatorias_fecha_inicio_origen_check;
ALTER TABLE convocatorias ADD CONSTRAINT convocatorias_fecha_inicio_origen_check
    CHECK (fecha_inicio_origen IN ('bdns', 'texto', 'calculada'));
ALTER TABLE convocatorias DROP CONSTRAINT IF EXISTS convocatorias_fecha_fin_origen_check;
ALTER TABLE convocatorias ADD CONSTRAINT convocatorias_fecha_fin_origen_check
    CHECK (fecha_fin_origen IN ('bdns', 'texto', 'calculada'));

COMMENT ON COLUMN convocatorias.fecha_inicio_origen IS
    'Origen de fecha_inicio_solicitud: bdns (campo de BDNS), texto (escrita en text_inicio) o calculada (estimada desde text_inicio). NULL si no hay fecha.';
COMMENT ON COLUMN convocatorias.fecha_fin_origen IS
    'Origen de fecha_fin_solicitud: bdns (campo de BDNS), texto (escrita en text_fin) o calculada (estimada desde text_fin). NULL si no hay fecha.';

-- 3. Verificación
DO $$
DECLARE
    v_cols INTEGER;
    v_checks INTEGER;
BEGIN
    SELECT count(*) INTO v_cols
    FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'convocatorias'
      AND column_name IN ('fecha_inicio_origen', 'fecha_fin_origen');

    SELECT count(*) INTO v_checks
    FROM pg_constraint
    WHERE conrelid = 'public.convocatorias'::regclass
      AND conname IN ('convocatorias_fecha_inicio_origen_check', 'convocatorias_fecha_fin_origen_check');

    IF v_cols = 2 AND v_checks = 2 THEN
        RAISE NOTICE 'OK — convocatorias tiene fecha_inicio_origen y fecha_fin_origen';
    ELSE
        RAISE EXCEPTION 'ERROR — migración 014 incompleta (columnas: %, checks: %)', v_cols, v_checks;
    END IF;
END;
$$;

COMMIT;
