-- =============================================================================
-- Migración 009: ficha estandarizada por convocatoria (convocatoria_estandarizacion)
--
-- Motivo: el matching de la plataforma IDR necesita saber para quién es cada
--         convocatoria (beneficiarios, tamaño, territorio, CNAE, cuantías,
--         plazos, minimis, exclusiones) en una forma comparable con el perfil
--         del cliente. La tarea manual estandarizarConvocatorias.py genera con
--         un LLM una ficha JSON por convocatoria a partir de documento_chunks
--         y la guarda aquí, con su trazabilidad (versiones de esquema y
--         prompt, modelo, hash del texto enviado, tokens y coste).
--
--         Tabla aparte (no columna en convocatorias): el UPSERT de la ingesta
--         reescribe esas filas a diario y esta tabla queda fuera de su camino.
--         ON DELETE CASCADE sigue a la convocatoria. Solo crea esta tabla y
--         sus índices; no toca tablas existentes ni concede permisos.
--
-- Ejecutar: psql -U postgres -d oceano_azul -f migrations/009_convocatoria_estandarizacion.sql
-- Antes:    backup -> pg_dump -U postgres oceano_azul > backup.sql
-- Vuelta atrás: DROP TABLE convocatoria_estandarizacion;
-- Nota:     escrita para ser re-ejecutable (IF NOT EXISTS). No depende de
--           documento_chunks (la tarea comprueba aparte que exista).
-- =============================================================================

BEGIN;

-- 1. Tabla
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

-- 2. Verificación
DO $$
DECLARE
    v_tabla  BOOLEAN;
    v_estado BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = 'convocatoria_estandarizacion'
    ) INTO v_tabla;

    SELECT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'convocatoria_estandarizacion'
          AND column_name = 'estado'
    ) INTO v_estado;

    IF v_tabla AND v_estado THEN
        RAISE NOTICE 'OK — convocatoria_estandarizacion presente (con columna estado)';
    ELSE
        RAISE EXCEPTION 'ERROR — migración 009 incompleta (falta convocatoria_estandarizacion o su columna estado)';
    END IF;
END;
$$;

COMMIT;
