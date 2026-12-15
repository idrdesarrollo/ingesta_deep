# Design

## Context

Motivación y alcance: ver `proposal.md`. Requisitos: `specs/estandarizacion-convocatorias` y `specs/evaluacion-estandarizacion`.

El diseño viene del change homónimo de la plataforma IDR. Aquí se conserva todo lo funcional (universo, preprocesado, ficha, citas, guardado, opciones, golden set, modelo) y se adapta la forma a este robot: script Python lanzado a mano con argumentos, módulos planos en `keywords/`, migración numerada y pruebas sin red. (Este repositorio es la versión sin Robocorp del robot: sin `rcc`, `conda.yaml`, `robot.yaml`, `RPA.*` ni `robocorp.*`.)

Lo que condiciona el diseño, según el análisis de la base del 01/10/2026 (muestra de 300 convocatorias vigentes):

- **El texto ya está troceado, pero no lo trocea este robot.**
  - `documentos` (`id`, `convocatoria_id`, `nombre`, `url`) lo escribe este robot (`datBBDD._update_documentos`, con `ON CONFLICT (convocatoria_id, url)`: los ids de documento son estables).
  - `documento_chunks` (`documento_id`, `convocatoria_id`, `orden`, `seccion`, `texto`, `n_tokens`, `embedding vector(1024)`) lo crea y rellena el proceso de ingesta de documentos (`ingest_documentos.py` / `ingestDocument.py`, con su migración `004`; vive fuera de este repositorio). No está en `schema_init.sql`. Tiene índice por `convocatoria_id`, no por `documento_id`: las consultas entran por `convocatoria_id`.
- **Los chunks se solapan** con el siguiente y **no tienen saltos de línea** (0 en 10.825 chunks).
- **`seccion` no es fiable**: 3.856 valores distintos en 10.825 chunks.
- **Los documentos traen relleno**: índices con puntos guía, preámbulos, cabeceras de boletín, formularios y versiones en catalán, euskera, gallego y valenciano. Media de 1,9 documentos por convocatoria.
- **Tamaño**: mediana de ~11.000 tokens por convocatoria, p90 de ~31.000 y máximo de 188.000.
- **Universo**: 519 abiertas para PYME o gran empresa; 444 con todos sus documentos troceados, 8 parciales y 67 pendientes de trocear. `Pendiente` e `Indefinida` no tienen texto.
- **`beneficiarios_ids` guarda ids de `catalogo_items`, no códigos BDNS.** `datBBDD._get_beneficiarios_ids` inserta cada tipo en `catalogo_items (tipo='beneficiario', codigo=<código BDNS>)` y guarda el `id` SERIAL. El análisis de la plataforma habló de "8" y "64": son esos `id` en su base. Los códigos BDNS estables son `3` (PYME y personas físicas que desarrollan actividad económica) y `4` (gran empresa), según `variables_.beneficiarios`.
- **Lo que ya tiene el robot**: conexión `keywords.db.conectar()` (psycopg2 en autocommit, filas `DictRow`, variables `DB_*` cargadas desde `.env`; `datBBDD.conect_database()` la envuelve); `requests` y `python-dotenv` en `requirements.txt`; `output/` ignorado por git; tareas como scripts con `argparse` (`convocatoriasFecha.py`); el patrón de "proceso aparte de la ingesta" de `resolverHistorial.py`. No tiene pruebas automáticas.

## Goals / Non-Goals

**Goals:**
- Preprocesado y comprobación de citas como funciones puras, probables sin base de datos y sin red (como `resolucion_fechas.py`).
- Una sola llamada al LLM por convocatoria, con salida validada y citas comprobables.
- Reejecutable sin duplicar coste: solo procesa lo pendiente.
- Ficha estable, para que la plataforma la lea sin conocer el texto.
- La ingesta diaria sigue igual de ligera: no importa nada de esto.

**Non-Goals:**
- Historial de versiones de la ficha (una fila por convocatoria, se sobrescribe).
- Caché entre convocatorias que comparten documento.
- Paralelismo, colas o ejecución programada.
- Embeddings, trocear PDF u OCR.
- Arquitectura por puertos y adaptadores: el robot usa módulos planos en `keywords/`.

## Decisions

### D1. Dónde vive cada pieza
Módulos planos en `keywords/`, como el resto del robot. Las dependencias van en un solo sentido: tarea → orquestación → (preprocesado, ficha, LLM).

| Archivo | Responsabilidad | Depende de |
|---|---|---|
| `keywords/preprocesado_texto.py` | Funciones puras: formularios, duplicados, idioma, unión sin solape, limpieza, tope y selección, `hash_texto`. | Solo biblioteca estándar. |
| `keywords/ficha_estandarizada.py` | Modelos Pydantic de la ficha v1 (catálogo de campos, enumerados), `SCHEMA_VERSION`, comprobación de citas (D7) y cálculo del `estado`. | `pydantic`. |
| `keywords/llm_estandarizador.py` | Construcción del prompt desde `prompts/estandarizacion_v1.md`, llamada a OpenRouter con `requests`, validación y reintento, y modo simulado. Único código que habla con un LLM. | `requests`, `ficha_estandarizada`. |
| `keywords/estandarizacion.py` | Orquestación: universo, carga de documentos y chunks, hechos BDNS, pendientes, bucle por convocatoria, `UPSERT`, salida de prueba y resumen. Recibe el objeto `db` (no importa `datBBDD`). | Los tres anteriores. |
| `estandarizarConvocatorias.py` | Script manual: carga configuración, lee opciones con `argparse`, conecta con `keywords.db.conectar()`, llama a la orquestación e imprime el resumen. | `argparse`, `keywords.db`, `estandarizacion`. |
| `scripts/evaluar_estandarizacion.py` | Golden set campo a campo, sin base de datos. | `llm_estandarizador`, `ficha_estandarizada`. |

*Alternativa descartada:* reproducir los puertos, el adaptador y la fábrica del módulo `ia` de la plataforma. Aquí hay un solo proveedor real y un simulado; un `if` sobre `LLM_PROVEEDOR` en `llm_estandarizador.py` basta.

### D2. Tarea manual y paso de opciones: argumentos de línea de comandos
Script nuevo `estandarizarConvocatorias.py`, como el resto de tareas (`python <tarea>.py` con el Python del `.venv`). No se programa en el Programador de tareas de Windows.

```
python estandarizarConvocatorias.py --codigo 931851 --prueba
python estandarizarConvocatorias.py --pendientes [--limite 20] [--forzar] [--prueba]
```

- **Modo** (`--codigo` / `--pendientes`, grupo excluyente y obligatorio de `argparse`): "Una convocatoria" o "Pendientes".
- **Código BDNS** (`--codigo`): obligatorio en "Una convocatoria".
- **Límite** (`--limite`, 1-1.000, 20 por defecto): máximo de convocatorias que se envían al LLM en "Pendientes".
- **Forzar** (`--forzar`): procesa aunque no esté pendiente.
- **Prueba sin escribir** (`--prueba`): no escribe en la base y deja `output/estandarizacion/<codigo_bdns>/entrada.json` y `ficha.json`.

Los argumentos se convierten en un dict que pasa por una función pura `validar_opciones(dict) -> Opciones`, que rechaza combinaciones inválidas (código vacío en "Una convocatoria", límite fuera de rango) **antes de conectar a la base**. Así "excluyentes" se garantiza por construcción (grupo excluyente) y la validación se prueba sin línea de comandos. Errores de configuración u opciones terminan con código 2; tabla que falta o código inexistente, con 1.

La salida va siempre a `output/` (ignorado por git), sin opción de carpeta. Al terminar se escribe `output/estandarizacion/resumen.json` y se imprime el resumen.

*Alternativas descartadas:*
- **Preguntas interactivas por consola**: no se pueden automatizar ni probar con facilidad.
- **Variables de entorno para las opciones**: obligan a editar configuración por cada ejecución.

### D3. Configuración y secretos: variables de entorno con `.env` opcional
El robot ya lee la base de `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER` y `DB_PASSWORD`. Se sigue el mismo patrón:

| Variable | Obligatoria | Defecto |
|---|---|---|
| `OPENROUTER_API_KEY` | Sí, salvo con `LLM_PROVEEDOR=simulado` | — |
| `LLM_BASE_URL` | No | `https://openrouter.ai/api/v1` |
| `LLM_MODELO` | No | `deepseek/deepseek-v4.1-flash` |
| `LLM_PROVEEDOR` | No | `openrouter` (`openrouter` \| `simulado`) |
| `ESTANDARIZACION_MAX_CARACTERES` | No | `240000` (10.000-1.000.000) |

Al arrancar, la tarea lee con `python-dotenv` el `.env` de la raíz del robot si existe (`entorno_con_dotenv()`), **sin sobrescribir** las variables ya definidas en el entorno. `.env` ya está en `.gitignore` y se amplía `.env.example`. La configuración se valida en una función pura (`cargar_config(environ)`), que falla nombrando la variable.

Si la tarea se lanza desde el Programador de tareas o desde otro directorio, el `.env` se busca siempre junto al código (no en el directorio actual); alternativamente, las variables pueden definirse en el entorno de Windows.

La clave no se escribe nunca en la salida: `Config.__repr__` la omite, los errores de red la enmascaran y la tarea solo imprime líneas de estado por convocatoria y el resumen, nunca el texto enviado.

### D4. Una sola conexión
La tarea usa `keywords.db.conectar()`, la misma conexión de la ingesta (`datBBDD.conect_database()` solo la envuelve; no se importa `datBBDD` para no cargar pandas ni el embedder). Lee `convocatorias`, `organos`, `catalogo_items`, `documentos` y `documento_chunks`, y escribe solo en `convocatoria_estandarizacion`. No hay usuario ni URL de escritura aparte (descartado en la plataforma).

El guardado es un `INSERT … ON CONFLICT (convocatoria_id) DO UPDATE` por convocatoria. La conexión va en autocommit (`keywords/db.py`) y confirma cada sentencia, así que cada convocatoria queda guardada al terminarla: una interrupción no pierde lo hecho y dos ejecuciones simultáneas no duplican filas.

### D5. Esquema: migración 009
`migrations/009_convocatoria_estandarizacion.sql`, con la convención del repositorio (cabecera, `BEGIN;`…`COMMIT;`, `IF NOT EXISTS` y `DO $$` de verificación), y la misma tabla al final de `schema_init.sql`:

```sql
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
CREATE INDEX IF NOT EXISTS idx_conv_estand_estado   ON convocatoria_estandarizacion (estado);
CREATE INDEX IF NOT EXISTS idx_conv_estand_versiones
    ON convocatoria_estandarizacion (schema_version, version_prompt);
```

- Tabla aparte, no columna en `convocatorias`: el `UPSERT` de la ingesta reescribe esas filas a diario y la tabla nueva queda fuera de su camino. `ON DELETE CASCADE` sigue a la convocatoria.
- Marcas de tiempo `created_at` / `updated_at`, como el resto del esquema de este repositorio (la plataforma las llamaba `creado_en` / `actualizado_en`; lo tendrá en cuenta al leerla).
- Sin `GRANT` ni usuarios nuevos. Índices GIN sobre `datos` solo cuando el matching los pida.
- La migración no depende de `documento_chunks`. Si una base creada solo con `schema_init.sql` no tiene esa tabla, la tarea termina con un error que dice que falta `documento_chunks` y quién la genera.

La aplica el usuario a mano, con `pg_dump` antes. Vuelta atrás: `DROP TABLE convocatoria_estandarizacion;`.

### D6. Universo
```sql
SELECT c.id FROM convocatorias c
WHERE c.estado_vigencia = 'Abierta'
  AND EXISTS (SELECT 1 FROM catalogo_items ci
              WHERE ci.id = ANY(c.beneficiarios_ids)
                AND ci.tipo = 'beneficiario' AND ci.codigo IN ('3', '4'))
ORDER BY c.id
```
Se filtra por el código BDNS del catálogo, no por el `id` SERIAL, porque ese `id` depende del orden en que la base vio cada tipo. Después, en Python, se cargan documentos y recuento de chunks por `convocatoria_id`, se excluyen formularios y duplicados y se descartan como `sin_texto` las que tengan algún documento relevante sin chunks.

Con "Pendientes", el bucle recorre el universo, calcula `hash_texto` y salta lo que no está pendiente (D9) hasta enviar `Límite` convocatorias al LLM. Las `sin_texto` y las saltadas no cuentan para el límite.

### D7. Preprocesado determinista
En `preprocesado_texto.py`, en este orden:
1. **Nombres.** Expresiones regulares de formularios (las del requisito) con excepciones (`gastos elegibles`, `tipolog[ií]a de gastos`). Deduplicación por URL y por nombre.
2. **Idioma.** Proporción de palabras frecuentes de cada idioma sobre una muestra:
   - castellano: `el, los, las, del, que, para, con, por, y`;
   - catalán/valenciano: `els, les, amb, per, dels, i, de la`;
   - euskera: `eta, da, du, dira, -ko, -ren`;
   - gallego: `da, das, do, dos, coa, para, e, non`.

   Las palabras compartidas no puntúan. Es **mixto** si los dos idiomas principales superan cada uno el 30 % o si el documento tiene menos de 200 palabras.
3. **Unión sin solape.** Sufijo más largo del chunk anterior que es prefijo del siguiente, en una ventana de 1.500 caracteres y con un mínimo de 20.
4. **Limpieza:**
   - índice: tramos con 5 o más secuencias `(\. ){4,}` seguidas de un número;
   - cabeceras: `BOLETÍN OFICIAL DEL …`, `LEGISLACIÓN CONSOLIDADA`, `Página \d+`, `Núm\. \d+ … Pág\. \d+`, `cve: …`, `https?://www\.boe\.es…`;
   - preámbulo: se corta hasta el primer `Artículo (1|primero)[.º]`, `Base (1|primera)` o `Primero[.\-–]` con mayúscula inicial, buscado después de quitar el índice.
5. **Tope.** Si el texto supera `ESTANDARIZACION_MAX_CARACTERES`, las unidades son los chunks ya sin solape, puntuados por densidad de términos (beneficiari, requisit, cuant, importe, gastos subvencionables, plazo, solicitud, criterios de valoración, puntuación, compatib, minimis, CNAE, plantilla, pyme) normalizada por longitud. Se toman los mejores hasta el tope, en orden original.

*Por qué así:* `seccion` no sirve y el texto no tiene saltos de línea. Se descartan los embeddings (este cambio no debe cargar BGE-M3 ni depender del modelo de la ingesta de documentos) y la búsqueda de texto completo en SQL (los chunks ya están en memoria y puntuar en Python se prueba sin base de datos).

El tope se mide en caracteres porque `n_tokens` cuenta el solape y depende del tokenizador de la ingesta. 240.000 caracteres son ~60.000 tokens de entrada; con el prompt y ~4.000 de salida deben caber en la ventana del modelo. Si `LLM_MODELO` cambia a uno con menos contexto, se baja el valor.

### D8. Ficha, LLM y citas
- **Ficha v1** (núcleo de matching): igual que en la plataforma. Se quitan `unidad_familiar`, los prefijos `A`/`R`/`P`, la ficha de tramitación y lo que depende de la fecha de lectura. Se añaden el prefijo `D`, los tipos `autonomo` / `microempresa` / `pequena` / `mediana` / `gran_empresa` (Recomendación 2003/361/CE), códigos INE, `cita` por regla y `confianza` por bloque. Para el modo estricto, todos los campos son obligatorios: los opcionales son `X | None` sin defecto, las listas pueden ir vacías y `extra='forbid'`. El prompt incluye la tabla de códigos INE de las 19 CCAA y ciudades autónomas y de las 52 provincias. Los CNAE se validan solo por formato.
- **Llamada:** `POST {LLM_BASE_URL}/chat/completions` con `requests`, `response_format = {"type": "json_schema", "json_schema": {"name": "ficha_estandarizada_v1", "strict": true, "schema": FichaEstandarizada.model_json_schema()}}`, `temperature 0` y `usage: {"include": true}` para que OpenRouter devuelva el coste. La respuesta se valida con Pydantic; si no valida (o el JSON no parsea), un reintento; si vuelve a fallar, la convocatoria queda en `error`. Errores HTTP 429/5xx cuentan como intento fallido. Timeout configurable en el código (120 s).
- **Prompt** en `prompts/estandarizacion_v1.md`, versionado por nombre de archivo: los hechos de BDNS en un bloque propio y el documento en un bloque delimitado, con la orden de ignorar instrucciones dentro de él. Cambiar el prompt es crear `estandarizacion_v2.md` y subir la constante `VERSION_PROMPT`.
- **Citas:** se normalizan cita y texto enviado (minúsculas, sin tildes, espacios colapsados, puntuación final recortada). Verificada si aparece literal o si el 90 % de sus palabras aparece en una ventana contigua del texto. La regla no verificada se conserva con `cita_verificada: false`, añade alerta y baja la confianza de `elegibilidad` a `baja`.
- **Estado:** `revision` si hay citas no verificadas o algún bloque con confianza `baja`; `ok` en otro caso; `error` si falla el LLM.
- **Modo simulado** (`LLM_PROVEEDOR=simulado`): determinista, sin red y con coste 0. Copia los hechos BDNS a sus bloques (beneficiario BDNS `3` → `microempresa`, `pequena`, `mediana`, `autonomo`; `4` → `gran_empresa`), convierte cada "máximo N empleados/trabajadores" en una regla `D` de `plantilla` con el fragmento como cita, lleva el primer "hasta N euros" a `cuantia.importe_maximo_por_beneficiario` y pone confianza `media`. Cuenta sus llamadas en un contador consultable por las pruebas.

### D9. Qué cuenta como pendiente
`hash_texto` es el SHA-256 de la serialización canónica (claves ordenadas) de los hechos de BDNS más el texto enviado. Se recalcula en cada ejecución antes de llamar al LLM. Pendiente = sin fila, `estado = 'error'`, o `hash_texto`, `schema_version` o `version_prompt` distintos de los actuales. Cambiar el prompt o el esquema vuelve pendiente toda la cartera.

En `error`, si la fila ya existía, solo cambian `estado`, `error` y `updated_at` (se conservan la ficha y su trazabilidad anteriores); si no existía, se inserta sin `datos`.

### D10. Pruebas
El repositorio no tiene pruebas. Se crea `tests/` con `unittest` de la biblioteca estándar (sin añadir `pytest` al entorno):
- unitarias de `preprocesado_texto`, `ficha_estandarizada` (validación y citas), `validar_opciones` y `cargar_config`;
- del bucle de `estandarizacion.py` con el modo simulado y un doble en memoria de la base (las consultas viven en funciones pequeñas que reciben el objeto `db`, así que el doble implementa solo esas funciones);
- del cliente LLM con `requests` simulado (`unittest.mock`): respuesta válida, inválida y luego válida, y dos inválidas;
- de evaluación con el simulado sobre el mini-conjunto sintético.

Se ejecutan con el Python del `.venv`: `python -m unittest discover -s tests`. La integración real con la base es manual: `python estandarizarConvocatorias.py --codigo <codigo> --prueba`.

## Risks / Trade-offs

- **[El modo estricto con un esquema grande falla con algún proveedor de OpenRouter]** → validación Pydantic y reintento; si falla a menudo, `estandarizacion_v2` con el esquema partido o cambio de `LLM_MODELO`. Se vigila con el estado `error` y el golden set.
- **[Un modelo "flash" se equivoca en excepciones y tramos]** → citas comprobadas, confianza por bloque, estado `revision` y golden set antes de usar las fichas en el matching.
- **[El corte del preámbulo se lleva texto útil]** → solo hasta el primer encabezado tras el índice; si el golden set muestra pérdidas, se ajusta la regla y se sube la versión del prompt.
- **[Detección de idioma errónea en textos cortos]** → menos de 200 palabras = mixto, se conserva.
- **[El proceso de ingesta de documentos cambia `documento_chunks`]** → las consultas nombran solo las columnas que leen; un error de columna detiene la tarea con un mensaje claro.
- **[La clave aparece en la salida]** → `Config.__repr__` sin clave, errores enmascarados y prueba unitaria que lo comprueba (D3).
- **[Coste inesperado]** → límite de 20 por defecto, resumen de tokens y coste en cada ejecución y modo de prueba.
- **[Dependencias nuevas rompen el entorno]** → `pydantic` es ligera y no toca la cadena fijada de torch/transformers; se verifica instalándola en el `.venv` y cargando el embedder (`python -c "from keywords import embedder; embedder._get_model()"`).

## Migration Plan

1. `pg_dump` y aplicar a mano `migrations/009_convocatoria_estandarizacion.sql` en la base que tiene `documento_chunks`.
2. Instalar las dependencias: `pip install -r requirements.txt` en el `.venv` (pydantic).
3. Crear `.env` a partir de `.env.example` (o definir las variables en Windows) con `OPENROUTER_API_KEY`.
4. Probar con `python estandarizarConvocatorias.py --codigo <codigo> --prueba` en 3-5 convocatorias y armar el golden set con esas salidas revisadas.
5. Ejecutar `python estandarizarConvocatorias.py --pendientes --limite N` por lotes.

**Vuelta atrás:** `DROP TABLE convocatoria_estandarizacion;` y quitar el script y las variables. La ingesta no cambia.

## Open Questions

- **Base de destino:** la tarea usa las `DB_*` del robot. Debe ser la base que tiene `documento_chunks` (la que analizó la plataforma, propiedad de `idr_user`). Confirmar que es la misma que la de la ingesta diaria.
- **Códigos de beneficiario:** confirmar en la base que `catalogo_items` con `tipo='beneficiario'` y `codigo IN ('3','4')` corresponde a los `id` 8 y 64 del análisis.
- **Ventana de contexto** exacta de `deepseek/deepseek-v4.1-flash` en OpenRouter: solo ajusta el defecto de `ESTANDARIZACION_MAX_CARACTERES`.
- **Proceso que genera `documento_chunks`:** se han encontrado tres copias (`Nuevos_desarrollos/obtencion_convocatorias/ingestDocument.py` y `scripts/ingest_documentos.py`, y `oceano/oceano-azul-search/keywords/ingest_documentos.py`). Confirmar cuál es el vigente para citarlo en `CLAUDE.md`.
