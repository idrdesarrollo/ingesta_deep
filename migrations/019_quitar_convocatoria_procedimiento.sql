-- =============================================================================
-- Migración 019: quitar la tabla convocatoria_procedimiento
--
-- Motivo: la sugerencia de procedimiento se retiró de la ingesta el
--   2026-12-14 (commit 7df3bbc): la plataforma IDR asigna el procedimiento al
--   hacer el matching. sugerirProcedimiento.py ya no se ejecuta (su paso de
--   ejecutar_ingesta.bat está comentado) y la tabla no se actualiza. Nadie la
--   lee: la plataforma lo confirmó, y no hay vistas, claves externas ni
--   permisos que dependan de ella.
--
--   1. DROP TABLE convocatoria_procedimiento (se va con ella su índice
--      idx_conv_proc_procedimiento y su CHECK de confianza).
--   2. NO se toca el CHECK de etapa de errores_procesamiento: 'procedimiento'
--      se queda como valor permitido. Quitarlo obligaría a borrar o cambiar
--      las filas de esa etapa que hubiera, y que siga permitido no molesta.
--
-- Ejecutar: psql -h <DB_HOST> -p <DB_PORT> -U <DB_USER> -d <DB_NAME> -f migrations/019_quitar_convocatoria_procedimiento.sql (valores de .env)
-- Antes:    backup -> backup_oceano_azul.bat (pg_dump de la base de .env).
--           Las 1.471 sugerencias guardadas se pierden: el backup es la
--           única copia.
-- Orden:    después del commit 7df3bbc (paso del .bat comentado). Si se
--           ejecuta sugerirProcedimiento.py después de esta migración, falla
--           al leer y al guardar: la tabla ya no existe.
-- Vuelta atrás: ejecutar otra vez migrations/018_convocatoria_procedimiento.sql
--           (crea la tabla vacía) y, si hacen falta los datos, restaurarlos
--           desde el backup:
--           pg_restore -d <DB_NAME> --data-only -t convocatoria_procedimiento <backup>
-- Nota:     re-ejecutable (DROP TABLE IF EXISTS).
-- =============================================================================

BEGIN;

-- 1. Quitar la tabla (con su índice y su CHECK)
DROP TABLE IF EXISTS convocatoria_procedimiento;

-- 2. Verificación
DO $$
DECLARE
    v_tabla  INT;
    v_indice INT;
BEGIN
    SELECT count(*) INTO v_tabla FROM information_schema.tables
     WHERE table_schema = 'public' AND table_name = 'convocatoria_procedimiento';
    SELECT count(*) INTO v_indice FROM pg_indexes
     WHERE schemaname = 'public' AND indexname = 'idx_conv_proc_procedimiento';

    IF v_tabla = 0 AND v_indice = 0 THEN
        RAISE NOTICE 'OK — migración 019 aplicada (convocatoria_procedimiento quitada)';
    ELSE
        RAISE EXCEPTION 'ERROR — migración 019 incompleta (tabla: %, índice: %)', v_tabla, v_indice;
    END IF;
END;
$$;

COMMIT;
