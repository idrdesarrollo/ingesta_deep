# Proposal

## Why

El matching de la plataforma IDR necesita saber **para quién es** cada convocatoria (tipo de beneficiario, tamaño de empresa, territorio, CNAE, cuantías, plazos, minimis, exclusiones) en una forma que se pueda comparar con el perfil del cliente. Hoy la base solo guarda los datos estructurados de BDNS (los escribe este robot) y el texto troceado de los documentos (`documento_chunks`, lo escribe el proceso de ingesta de documentos, que no vive en este repositorio), sin normalizar. Queremos una **ficha JSON estandarizada por convocatoria**, generada con un LLM a partir del texto útil, que más adelante alimente varios porcentajes de matching.

El análisis de la base (01/10/2026) muestra que es viable y barato: ~450 convocatorias abiertas para PYME, autónomos con actividad o gran empresa tienen el texto ya troceado, la mediana es de ~11.000 tokens por convocatoria y el coste estimado con `deepseek/deepseek-v4.1-flash` es de ~1-2 $ para toda la cartera vigente. Los problemas están en el texto, no en el coste: chunks solapados, sin saltos de línea, `seccion` poco fiable, índices, preámbulos, formularios y versiones duplicadas en catalán, euskera, gallego o valenciano.

El cambio se diseñó en la plataforma IDR y se traslada aquí porque la ficha se escribe en la misma base que alimenta este robot y el equipo quiere lanzarla a mano como un script más del robot (`python <tarea>.py`), como el resto de tareas.

**Decisión de alcance.** El `CLAUDE.md` de este repositorio deja fuera "la generación con LLM" y "el troceado de PDF / `documento_chunks`" salvo que se decida antes. Con este cambio se decide:
- **entra** una tarea manual, separada de la ingesta, que **lee** `documento_chunks` y llama a un LLM para generar la ficha;
- **sigue fuera** trocear PDF, el OCR, los embeddings de fragmentos, la recuperación híbrida y cualquier llamada a un LLM desde la ingesta diaria. La ruta caliente (`databaseInsert()`) no cambia.

## What Changes

- **Preprocesado determinista (sin IA ni embeddings)** del texto de cada convocatoria a partir de `documentos` y `documento_chunks`:
  - excluir documentos de formulario por nombre;
  - quitar documentos duplicados por URL y nombre;
  - preferir la versión en castellano cuando hay versiones en otro idioma;
  - unir los chunks sin el solape;
  - limpiar índice, preámbulo y cabeceras de boletín;
  - si el texto limpio supera `ESTANDARIZACION_MAX_CARACTERES` (240.000), seleccionar fragmentos por densidad de términos.
- **Ficha JSON v1 del núcleo de matching** con un esquema Pydantic: beneficiarios, reglas de elegibilidad con catálogo cerrado de campos y cita obligatoria, territorio, sectores, cuantía, plazos, procedimiento, compatibilidad y minimis, y confianza por bloque. Los hechos de BDNS entran al prompt como bloque aparte, y la `descripcion` BDNS indica qué línea extraer cuando un documento cubre varias. Las citas se comprueban en código.
- **Cliente LLM propio del robot** (`keywords/`): OpenRouter con API compatible con OpenAI, `response_format` `json_schema` estricto, validación Pydantic y un reintento. Incluye un **modo simulado** determinista para probar sin red ni coste.
- **Tabla nueva `convocatoria_estandarizacion`** (migración `009` y `schema_init.sql`), con la ficha en `jsonb` y su trazabilidad (versiones de esquema y prompt, modelo, `hash_texto`, estado `ok` / `revision` / `error`, tokens y coste). Se escribe con `INSERT … ON CONFLICT` y commit por convocatoria, con la misma conexión que ya usa el robot (`DB_*`).
- **Tarea nueva, `estandarizarConvocatorias.py`**, script lanzable a mano (`python estandarizarConvocatorias.py`). Las opciones (una convocatoria con `--codigo`, o `--pendientes` con `--limite` —20 por defecto—, `--forzar` y `--prueba`) se pasan como argumentos de línea de comandos. La prueba sin escribir deja `entrada.json` y `ficha.json` en `output/`. Sin horario programado (no se añade al Programador de tareas de Windows).
- **Golden set de evaluación** campo a campo, con un script que no toca la base y un mini-conjunto sintético en el repositorio.
- **Documentación:** actualizar "Fuera de alcance" y el mapa del código en `CLAUDE.md`, y `ARQUITECTURA.md`.

Fuera de este cambio:
- el cálculo de los porcentajes de matching y la lectura de la tabla desde la plataforma IDR (es otro cambio, en ese repositorio);
- la ficha de tramitación (documentación, justificación, recursos, publicidad);
- ejecución programada, panel de calidad y paralelismo;
- trocear las convocatorias `Pendiente` e `Indefinida` y el OCR de PDF escaneados (proceso de ingesta de documentos).

## Capabilities

### New Capabilities
- `estandarizacion-convocatorias`: selección de convocatorias, preprocesado del texto, extracción del núcleo de matching con el LLM (y su modo simulado), guardado en la base y tarea manual.
- `evaluacion-estandarizacion`: golden set y script de evaluación de la estandarización campo a campo.

### Modified Capabilities
Ninguna (el repositorio no tiene specs publicadas).

## Impact

- **Código nuevo:**
  - `estandarizarConvocatorias.py` (tarea manual, script con `if __name__ == '__main__'` y `argparse`);
  - `keywords/preprocesado_texto.py`, `keywords/ficha_estandarizada.py`, `keywords/llm_estandarizador.py` y `keywords/estandarizacion.py`;
  - `prompts/estandarizacion_v1.md`;
  - `scripts/evaluar_estandarizacion.py`;
  - `tests/` (primeras pruebas del repositorio, con `unittest` de la biblioteca estándar).
- **Base de datos:** `migrations/009_convocatoria_estandarizacion.sql` y `schema_init.sql`. La aplica el usuario a mano (con `pg_dump` antes). No se tocan tablas existentes.
- **Dependencias (`requirements.txt`):** `pydantic` 2 con versión fijada. `python-dotenv` y `requests` ya están en el entorno del robot.
- **Configuración:** variables de entorno nuevas `OPENROUTER_API_KEY`, `LLM_BASE_URL`, `LLM_MODELO`, `LLM_PROVEEDOR` y `ESTANDARIZACION_MAX_CARACTERES`, cargables desde un `.env` local (ignorado por git) con `.env.example` versionado. La base sigue con `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER` y `DB_PASSWORD`.
- **Registro:** salida estándar con `print`, como el resto de tareas. Nunca se imprime la clave ni el texto de las convocatorias; `Config.__repr__` oculta la clave y los errores HTTP la enmascaran.
- **Ingesta diaria:** sin cambios. Ninguna tarea de ingesta importa los módulos nuevos.
- **Dependencia externa:** la tabla `documento_chunks` y su contenido los genera el proceso de ingesta de documentos (`ingest_documentos.py`, fuera de este repositorio). Este cambio solo los lee.
