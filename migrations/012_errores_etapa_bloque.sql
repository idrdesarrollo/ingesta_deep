-- =============================================================================
-- Migración 012: etapa 'bloque' en errores_procesamiento
--
-- Motivo: F-101. clasificarBloques.py (paso diario de ejecutar_ingesta.bat y
--         relleno de lo existente) clasifica con un LLM local el bloque de la
--         ficha de cada fragmento (documento_chunks.bloque, migración 011) y
--         registra los fragmentos que fallan. El CHECK de la 010 no admite
--         una etapa nueva, y 'documento' no sirve: la ingesta cierra esos
--         errores en cuanto el documento tiene fragmentos.
--
--         - Un error 'bloque' lleva documento_id, convocatoria_id y
--           contexto.chunk_id (sin FK: el fragmento se borra al reprocesar
--           su documento y el error pasa a 'descartado').
--         - Lo cierra Ejecucion.resolver_bloques() (keywords/registro_errores.py).
--         - Que Ollama no responda NO es un error de fragmento: no se registra.
--
--         Solo sustituye el CHECK de etapa; no toca filas.
--
-- Ejecutar: psql -U postgres -d oceano_azul -f migrations/012_errores_etapa_bloque.sql
-- Antes:    backup -> pg_dump -U postgres oceano_azul > backup.sql
-- Orden:    migración ANTES de clasificarBloques.py sin --ensayo. Sin ella el
--           registro de un fallo no entra (lo escribe por stderr y sigue).
-- Vuelta atrás (solo si no hay filas con etapa 'bloque'):
--           ALTER TABLE errores_procesamiento DROP CONSTRAINT errores_procesamiento_etapa_check;
--           ALTER TABLE errores_procesamiento ADD CONSTRAINT errores_procesamiento_etapa_check
--               CHECK (etapa IN ('listado', 'descarga', 'upsert', 'scoring', 'embedding',
--                                'cierre', 'historial_v9', 'documento'));
-- Nota:     re-ejecutable.
-- =============================================================================

BEGIN;

-- 1. CHECK de etapa con 'bloque'
ALTER TABLE errores_procesamiento DROP CONSTRAINT IF EXISTS errores_procesamiento_etapa_check;
ALTER TABLE errores_procesamiento ADD CONSTRAINT errores_procesamiento_etapa_check CHECK (
    etapa IN ('listado', 'descarga', 'upsert', 'scoring', 'embedding', 'cierre',
              'historial_v9', 'documento', 'bloque'));

-- 2. Verificación
DO $$
DECLARE
    v_def TEXT;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO v_def
    FROM pg_constraint
    WHERE conrelid = 'public.errores_procesamiento'::regclass
      AND conname = 'errores_procesamiento_etapa_check';

    IF v_def LIKE '%''bloque''%' AND v_def LIKE '%''documento''%' THEN
        RAISE NOTICE 'OK — errores_procesamiento admite la etapa bloque';
    ELSE
        RAISE EXCEPTION 'ERROR — migración 012 incompleta (CHECK: %)', v_def;
    END IF;
END;
$$;

COMMIT;
