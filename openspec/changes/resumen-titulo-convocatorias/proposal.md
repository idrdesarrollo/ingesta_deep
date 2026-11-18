# Proposal

## Why

En el listado del dashboard, una convocatoria solo se identifica por `convocatorias.descripcion`, que es el título oficial de BDNS: largo, administrativo (*"Extracto de la Orden de … por la que se convocan…"*) y que muchas veces no dice qué se subvenciona ni para quién. Queremos que cada convocatoria **nueva** tenga un título corto y legible y un resumen de 2–3 frases. Los generará un LLM local (Ollama) con toda la información que ya guardamos de ella, igual que la clasificación de fragmentos por bloque.

## What Changes

- **Columnas nuevas en `convocatorias`**: `titulo`, `resumen` y `resumen_version` (migración `013`) y `objetivo` y `objetivo_fuentes` (migración `015`), también en `schema_init.sql`. El UPSERT de `datBBDD.py` no las toca, así que BDNS nunca las reescribe.
- **Tarea nueva `resumirConvocatorias.py`**, con el patrón de `clasificarBloques.py`:
  - Genera `titulo` (≤ 90 caracteres) y `resumen` (2–3 frases en lenguaje llano y siempre en español) con el LLM de la estandarización (OpenRouter, `LLM_MODELO`; hoy `deepseek/deepseek-v4.1-flash`). Al principio era Ollama local; el 2026-11-17 el usuario decidió dejar los modelos locales (design.md §11).
  - **Objetivo** (añadido el 2026-11-17, como el «crear resumen» de la plataforma oceano): la finalidad de la convocatoria según sus bases, en la misma llamada. Sale solo de los fragmentos de las bases, que el modelo cita; `objetivo_fuentes` guarda los ids de los fragmentos citados. Sin fragmentos o sin cita válida, `objetivo` queda NULL: no se deduce de los datos de BDNS.
  - **Entrada**: los metadatos de BDNS (título oficial, órgano, presupuesto, plazos, finalidad, beneficiarios, sectores, regiones, instrumentos) y los fragmentos de `documento_chunks` de los bloques `objeto`, `beneficiarios` y `cuantia`. Si no hay fragmentos, solo los metadatos.
  - **Solo convocatorias nuevas**: las que no tienen `titulo` y entraron en la base desde una fecha de corte (`--desde`, obligatoria). En el despliegue será el día anterior al despliegue, para incluir las de ayer. Las anteriores no se tocan.
  - **Se genera una vez**: nunca sobrescribe un `titulo` ya guardado, aunque la convocatoria cambie después en BDNS.
  - **Espera a los documentos**, como mucho 2 días. Una convocatoria abierta cuyos documentos aún están por ingerir o cuyos fragmentos aún no tienen bloque se resume más tarde. Así el resumen, que es definitivo, no sale de los metadatos cuando en uno o dos días habría documentos.
  - Si OpenRouter no responde: `[AVISO]` y código 0, sin registrar nada; las pendientes se recogen al día siguiente. Clave rechazada o sin crédito: código 1.
  - Si falla una convocatoria: error en `errores_procesamiento` con la etapa nueva `resumen`. Tras 3 fallos pendientes se deja de intentar.
  - `--ensayo CSV` escribe lo que haría en un CSV sin tocar la base, para revisar el prompt antes de activarlo.
- **`ejecutar_ingesta.bat`**: paso nuevo después de `clasificarBloques` (usa sus bloques) y antes de la estandarización, con `RESUMEN_DESDE` y `LIMITE_RESUMEN`.
- **Fuera de alcance**:
  - generar título y resumen de las convocatorias anteriores al corte (no hay relleno);
  - regenerarlos cuando cambien la convocatoria, el prompt o el modelo;
  - usar `titulo` o `resumen` en el embedding, el FTS, el scoring o la estandarización;
  - cambios en el frontend o la API.

## Capabilities

### New Capabilities
- `resumen-convocatorias`: título corto y resumen de cada convocatoria nueva, generados con un LLM local fuera de la ingesta, una sola vez.

### Modified Capabilities
- `registro-errores-procesamiento`: la etapa `resumen` se añade a las etapas del registro. De paso, la lista de la spec recoge `bloque`, que ya existe en la base (migración 012) pero no estaba en la spec.

## Impact

- **Base de datos**: la migración `013_convocatorias_resumen.sql` añade 3 columnas que admiten NULL a `convocatorias` (sin reescribir filas), un CHECK de coherencia y la etapa `resumen` en el CHECK de `errores_procesamiento`. `schema_init.sql` se actualiza igual. Hay que hacer `pg_dump` antes.
- **Código nuevo**:
  - `keywords/resumen.py`: prompt, esquema, versión y llamada al LLM por `llm_estandarizador.peticion()` (antes: Ollama, reutilizando `comprobar_ollama` y `OllamaNoDisponible` de `keywords/bloques.py`.
  - `resumirConvocatorias.py`.
  - `tests/test_resumen.py` y `tests/test_resumir_convocatorias.py`.
- **Código modificado**:
  - `keywords/registro_errores.py`: nuevo `resolver_resumenes()`.
  - `ejecutar_ingesta.bat`.
  - `CLAUDE.md`: mapa del código y sección nueva.
- **Sin cambios**: `datBBDD.py` (el UPSERT lista sus columnas, así que no toca las nuevas), la imagen docker y `requirements.txt` (`requests` ya está).
- **Efecto secundario**: el UPDATE que guarda el resumen dispara `trg_conv_updated_at`, así que `updated_at` refleja también ese cambio.
- **Recursos**: sin GPU. OpenRouter con 8 peticiones en paralelo (~1 convocatoria/s) y ~0,0012 $ por convocatoria. `keywords/llm_estandarizador.py` pasa a exponer `peticion()` y `ErrorHTTP`.
