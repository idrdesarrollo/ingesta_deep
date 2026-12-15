-- =============================================================================
-- Migración 018: sugerencia de procedimiento por convocatoria
--
-- Motivo: cambio OpenSpec sugerencia-procedimiento (design.md §7).
--
--   1. convocatoria_procedimiento: una fila por convocatoria con el porcentaje
--      de encaje de cada procedimiento del catálogo de la plataforma IDR
--      (probabilidades, que suman 1), el más probable y su probabilidad
--      (confianza). La escribe solo sugerirProcedimiento.py (modelo de
--      decisión typesafe/jev-1.13 de OpenRouter). procedimiento_id y las
--      claves de probabilidades son ids de la tabla procedimiento de la base
--      de la plataforma: sin FK, es otra base. huella = sha256 de todo lo que
--      vio el modelo (convocatoria, catálogo, modelo y versión): si cambia, se
--      vuelve a clasificar.
--   2. etapa 'procedimiento' en errores_procesamiento: fallos de la sugerencia
--      de una convocatoria (respuesta sin la pregunta, refusal, probabilidades
--      no válidas). No es reprocesable; los cierra
--      Ejecucion.resolver_procedimientos().
--
-- Ejecutar: psql -h <DB_HOST> -p <DB_PORT> -U <DB_USER> -d <DB_NAME> -f migrations/018_convocatoria_procedimiento.sql (valores de .env)
-- Antes:    backup -> backup_oceano_azul.bat (pg_dump de la base de .env)
-- Orden:    antes de ejecutar sugerirProcedimiento.py sin --ensayo. Nada
--           anterior la usa: se puede aplicar en cualquier momento.
-- Vuelta atrás (quitar antes el paso del .bat):
--           DROP TABLE convocatoria_procedimiento;
--           restaurar el CHECK de etapa de 017, solo si no hay filas con etapa 'procedimiento'.
-- Nota:     re-ejecutable. No toca filas existentes.
-- =============================================================================

BEGIN;

-- 1. Sugerencia de procedimiento
CREATE TABLE IF NOT EXISTS convocatoria_procedimiento (
    convocatoria_id   BIGINT PRIMARY KEY
                          REFERENCES convocatorias(id) ON DELETE CASCADE,
    procedimiento_id  UUID NOT NULL,
    confianza         NUMERIC(5, 4) NOT NULL
                          CONSTRAINT convocatoria_procedimiento_confianza_check
                          CHECK (confianza BETWEEN 0 AND 1),
    probabilidades    JSONB NOT NULL,
    huella            TEXT NOT NULL,
    version           TEXT NOT NULL,
    tokens_entrada    INTEGER,
    coste             NUMERIC(12, 6),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_conv_proc_procedimiento
    ON convocatoria_procedimiento (procedimiento_id);

COMMENT ON TABLE convocatoria_procedimiento IS
    'Sugerencia de procedimiento de la plataforma IDR por convocatoria (sugerirProcedimiento.py). Ids de procedimiento de la base de la plataforma, sin FK.';
COMMENT ON COLUMN convocatoria_procedimiento.probabilidades IS
    '{"<uuid procedimiento>": probabilidad, ...}: todos los procedimientos ofrecidos; suman 1 (encaje relativo).';
COMMENT ON COLUMN convocatoria_procedimiento.huella IS
    'sha256 de la entrada del modelo (convocatoria, catálogo, modelo y versión). Distinta de la actual = reclasificar.';

-- 2. Etapa 'procedimiento'
ALTER TABLE errores_procesamiento DROP CONSTRAINT IF EXISTS errores_procesamiento_etapa_check;
ALTER TABLE errores_procesamiento ADD CONSTRAINT errores_procesamiento_etapa_check CHECK (
    etapa IN ('listado', 'descarga', 'upsert', 'scoring', 'embedding', 'cierre',
              'historial_v9', 'documento', 'bloque', 'resumen', 'objetivo', 'anuncio',
              'procedimiento'));

-- 3. Verificación
DO $$
DECLARE
    v_tabla INT;
    v_check INT;
    v_indice INT;
    v_etapa TEXT;
BEGIN
    SELECT count(*) INTO v_tabla FROM information_schema.columns
     WHERE table_schema = 'public' AND table_name = 'convocatoria_procedimiento'
       AND column_name IN ('convocatoria_id', 'procedimiento_id', 'confianza', 'probabilidades',
                           'huella', 'version', 'tokens_entrada', 'coste', 'created_at', 'updated_at');
    SELECT count(*) INTO v_check FROM pg_constraint
     WHERE conrelid = 'public.convocatoria_procedimiento'::regclass
       AND conname = 'convocatoria_procedimiento_confianza_check';
    SELECT count(*) INTO v_indice FROM pg_indexes
     WHERE schemaname = 'public' AND indexname = 'idx_conv_proc_procedimiento';
    SELECT pg_get_constraintdef(oid) INTO v_etapa FROM pg_constraint
     WHERE conrelid = 'public.errores_procesamiento'::regclass
       AND conname = 'errores_procesamiento_etapa_check';

    IF v_tabla = 10 AND v_check = 1 AND v_indice = 1
       AND v_etapa LIKE '%''procedimiento''%' AND v_etapa LIKE '%''anuncio''%' THEN
        RAISE NOTICE 'OK — migración 018 aplicada (convocatoria_procedimiento y etapa procedimiento)';
    ELSE
        RAISE EXCEPTION 'ERROR — migración 018 incompleta (columnas: %/10, check: %, índice: %, etapa: %)',
            v_tabla, v_check, v_indice, v_etapa;
    END IF;
END;
$$;

COMMIT;
