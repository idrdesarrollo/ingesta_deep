# Proposal

## Why

En la plataforma IDR, el procedimiento de una convocatoria (la plantilla de fases con la que se tramitan sus expedientes: Subvención estándar, CDTI H1, ENISA…) lo elige a mano un consultor (`convocatoria_plataforma.procedimiento_id`). Queremos que el robot, en el proceso diario, proponga para cada convocatoria vigente un **porcentaje de encaje con cada procedimiento** del catálogo de la plataforma, para que el consultor parta de una sugerencia. Se hace con un modelo de decisión (`typesafe/jev-1.13` en OpenRouter), y no con reglas, porque IDR va a enriquecer el detalle de los procedimientos: el modelo usará ese detalle sin tocar el código.

## What Changes

- **Tarea nueva `sugerirProcedimiento.py`** (paso nuevo de `ejecutar_ingesta.bat`, después de `resumirConvocatorias` y antes de la estandarización):
  - Lee el **catálogo de procedimientos de la base de la plataforma** en sesión de solo lectura: procedimientos del grupo `subvenciones` no archivados, con su nombre, descripción y fases. Los de `fiscalidad` no se ofrecen: sus expedientes no tienen convocatoria.
  - Por cada convocatoria **no cerrada** (`estado_vigencia <> 'Cerrada'`, hoy ~1.470) envía a Jev su información: metadatos de BDNS, título/resumen/objetivo del LLM si existen y los fragmentos de las bases de los bloques `objeto`, `beneficiarios` y `cuantia`. Lo hace con una pregunta `choice` cuyas opciones son los procedimientos.
  - Guarda la **probabilidad de cada procedimiento** (suman 1: es un encaje relativo entre los del catálogo), el más probable y su confianza.
  - **Se rehace sola** cuando cambia lo que vería el modelo: datos de la convocatoria, resumen, fragmentos, catálogo (nombre, descripción o fases de un procedimiento, altas y archivados), modelo o versión. Se detecta por una huella de la entrada. Una convocatoria que se cierra conserva su última sugerencia y no se vuelve a clasificar.
  - Plataforma sin conexión o catálogo con menos de 2 procedimientos: `[AVISO]` y código 0. OpenRouter sin responder: `[AVISO]` y código 0. Clave rechazada o sin crédito: código 1. Fallo de una convocatoria: error con etapa nueva `procedimiento`; tras 3 pendientes se deja de intentar.
  - `--ensayo CSV` (base de ingesta en solo lectura; sí llama a Jev), `--limite` y `--codigo`.
- **Cliente de la Decisions API de OpenRouter** (`POST /api/alpha/decisions`), junto al cliente de chat que ya existe, con la misma clave `OPENROUTER_API_KEY`.
- **Conexión de solo lectura a la base de la plataforma** con variables propias `PLATAFORMA_DB_*` en `.env`.
- **Fuera de alcance**:
  - mostrar la sugerencia en la plataforma o fijar el procedimiento automáticamente (cambio aparte en `plataforma_IDR`; aquí solo queda el dato listo para leer);
  - escribir en la base de la plataforma;
  - clasificar convocatorias cerradas;
  - aprender de las asignaciones manuales.

## Capabilities

### New Capabilities
- `sugerencia-procedimiento`: porcentaje de encaje de cada convocatoria vigente con los procedimientos del catálogo de la plataforma, calculado con un modelo de decisión y mantenido al día cuando cambian la convocatoria o el catálogo.

### Modified Capabilities
- `registro-errores-procesamiento`: se añade la etapa `procedimiento` y cómo se registran y se cierran sus errores.

## Impact

- **Base de datos de ingesta**: la migración `018_convocatoria_procedimiento.sql` crea la tabla `convocatoria_procedimiento` (una fila por convocatoria) y añade `procedimiento` al CHECK de etapa de `errores_procesamiento`. `schema_init.sql` se actualiza igual. La migración la ejecuta el usuario, con `pg_dump` antes.
- **Base de la plataforma**: solo `SELECT` sobre `procedimiento` y `fase_procedimiento`. Se recomienda un usuario de solo lectura con permiso únicamente sobre esas dos tablas.
- **Código nuevo**: `keywords/procedimientos.py`, `sugerirProcedimiento.py` y los tests `tests/test_procedimientos.py` y `tests/test_sugerir_procedimiento.py`.
- **Código modificado**:
  - `keywords/llm_estandarizador.py`: función `decision()` para la Decisions API;
  - `keywords/db.py`: `conectar_plataforma()`;
  - `keywords/registro_errores.py`: `resolver_procedimientos()`;
  - `ejecutar_ingesta.bat`: 10 pasos, con `LIMITE_PROCEDIMIENTOS`;
  - `.env.example` y `CLAUDE.md`.
- **Sin cambios**: `requirements.txt` (`requests` y `psycopg2` ya están), la imagen docker y el UPSERT de `datBBDD.py`.
- **Coste**: Jev 1.13 cuesta 0,042 $ por millón de tokens de entrada y 0 $ por los de salida. Son unos 4.000 tokens por convocatoria (~0,0002 $). La primera pasada (~1.470) sale por ~0,25 $ y las diarias por céntimos.
- **Riesgo**: la API de decisiones está en `alpha` y la documentación no confirma el formato de respuesta de la 1.13 (sus ejemplos son de la 1.14). La primera tarea es un ensayo real que lo confirma.
