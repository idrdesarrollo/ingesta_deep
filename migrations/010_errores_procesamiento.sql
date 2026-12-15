-- =============================================================================
-- Migración 010: registro de errores de procesamiento (errores_procesamiento)
--
-- Motivo: antes de la carga completa hay que saber qué convocatorias fallan,
--         en qué etapa y por qué, y poder reprocesarlas. Hasta ahora los
--         errores solo se imprimían (scorer, embedder, ingesta de documentos),
--         cortaban la carga (UPSERT) o no se distinguían (BDNS caído = "no
--         existe"). keywords/registro_errores.py escribe aquí una fila por
--         ocurrencia y reprocesarErrores.py la usa para reprocesar.
--
--         - Una fila por error, sin deduplicar: la historia es la traza.
--         - convocatoria_id con FK ON DELETE SET NULL: el error sobrevive al
--           borrado de la convocatoria; NULL si falló antes de existir.
--         - documento_id SIN FK a propósito: cuando _update_documentos borra
--           un documento, sus errores tienen que seguir diciendo cuál era
--           para poder pasarlos a 'descartado'.
--         - ejecucion_id lo genera Python (uuid4): no depende de uuid-ossp.
--
--         Solo crea esta tabla y sus índices; no toca tablas existentes.
--
-- Ejecutar: psql -U postgres -d oceano_azul -f migrations/010_errores_procesamiento.sql
-- Antes:    backup -> pg_dump -U postgres oceano_azul > backup.sql
-- Orden:    migración ANTES del código: ingest_documentos.py consulta esta
--           tabla al seleccionar documentos y sin ella no procesa nada.
-- Vuelta atrás: DROP TABLE errores_procesamiento;  (nada depende de ella)
-- Nota:     re-ejecutable (IF NOT EXISTS).
-- =============================================================================

BEGIN;

-- 1. Tabla
CREATE TABLE IF NOT EXISTS errores_procesamiento (
    id                     BIGSERIAL PRIMARY KEY,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ejecucion_id           UUID NOT NULL,
    tarea                  TEXT NOT NULL,
    etapa                  TEXT NOT NULL
                               CHECK (etapa IN ('listado', 'descarga', 'upsert', 'scoring',
                                                'embedding', 'cierre', 'historial_v9',
                                                'documento')),
    codigo_bdns            TEXT,
    convocatoria_id        BIGINT REFERENCES convocatorias(id) ON DELETE SET NULL,
    documento_id           INTEGER,               -- sin FK a propósito (ver cabecera)
    tipo_error             TEXT NOT NULL,
    http_status            INTEGER,
    mensaje                TEXT NOT NULL,
    traza                  TEXT,
    contexto               JSONB NOT NULL DEFAULT '{}',
    estado                 TEXT NOT NULL DEFAULT 'pendiente'
                               CHECK (estado IN ('pendiente', 'resuelto', 'descartado')),
    cerrado_at             TIMESTAMPTZ,
    cerrado_por_ejecucion  UUID
);

-- Selección del reproceso y cierre por convocatoria
CREATE INDEX IF NOT EXISTS idx_errores_pendientes_codigo
    ON errores_procesamiento (codigo_bdns, created_at)
    WHERE estado = 'pendiente';
-- La ingesta excluye documentos agotados y cierra sus errores
CREATE INDEX IF NOT EXISTS idx_errores_documento_pendiente
    ON errores_procesamiento (documento_id)
    WHERE etapa = 'documento' AND estado = 'pendiente';
CREATE INDEX IF NOT EXISTS idx_errores_ejecucion
    ON errores_procesamiento (ejecucion_id);
CREATE INDEX IF NOT EXISTS idx_errores_etapa
    ON errores_procesamiento (etapa, created_at);

-- 2. Verificación
DO $$
DECLARE
    v_tabla   BOOLEAN;
    v_indices INTEGER;
BEGIN
    SELECT EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = 'errores_procesamiento'
    ) INTO v_tabla;

    SELECT COUNT(*) INTO v_indices
    FROM pg_indexes
    WHERE schemaname = 'public'
      AND tablename = 'errores_procesamiento'
      AND indexname IN ('idx_errores_pendientes_codigo', 'idx_errores_documento_pendiente',
                        'idx_errores_ejecucion', 'idx_errores_etapa');

    IF v_tabla AND v_indices = 4 THEN
        RAISE NOTICE 'OK — errores_procesamiento presente con sus 4 índices';
    ELSE
        RAISE EXCEPTION 'ERROR — migración 010 incompleta (tabla: %, índices: %/4)', v_tabla, v_indices;
    END IF;
END;
$$;

COMMIT;
