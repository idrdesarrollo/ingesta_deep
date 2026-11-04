# Proposal

## Why

Antes de lanzar la carga completa, hay que saber qué convocatorias fallan y por qué, y poder reprocesarlas. Hoy los errores se pierden por cuatro vías:

- **Errores que solo se imprimen.** `scorer.calcular_y_guardar()` y `embedder.calcular_y_guardar()` capturan cualquier excepción y la imprimen por consola. No queda constancia en ningún sitio.
- **Errores que paran la carga.** `datBBDD.databaseInsert()` no captura nada. Un error en el UPSERT o en un catálogo (dato inesperado de BDNS, `KeyError`, error de PostgreSQL) corta el bucle de `convocatoriasFecha.py` / `convRecientes.py`, y el resto de convocatorias de esa ejecución no se procesa.
- **Errores que no se distinguen.** `datBBDD.consultar_convotaria()` devuelve `False` igual para "no es canónica", "BDNS respondió 204" y "BDNS respondió 500". Si las 5 peticiones lanzan excepción, devuelve `None`.
  - Por eso `updateInfo.py` **marca como `Cerrada` una convocatoria abierta cuando BDNS falla**. Es una corrupción silenciosa de datos.
- **Errores de listado invisibles.** En `listar_convocatorias.traer_convocatorias()`, una página que falla se salta sin aviso, y si falla la primera petición la función lanza `NameError`.
- **Documentos que fallan sin dejar rastro y se reintentan sin fin.** `ingest_documentos.py` solo imprime `✗ doc …` cuando no puede descargar o extraer un PDF (por ejemplo un 404 porque el documento ya no existe), y también cuando no saca texto. El documento sigue sin chunks, así que cada ejecución lo vuelve a intentar y gasta un hueco de `MAX_DOCS`.
  - Nadie comprueba si BDNS sigue listando el documento. `_update_documentos` borra los que la API ya no devuelve, pero solo cuando se re-guarda la convocatoria, y nunca si la API la devuelve sin ningún documento.

## What Changes

- **Tabla nueva `errores_procesamiento`** (migración `010`, también en `schema_init.sql`). Guarda una fila por error, con:
  - etapa, tarea, `ejecucion_id`, `codigo_bdns`, `convocatoria_id` y `documento_id`;
  - tipo de error, estado HTTP, mensaje, traza y contexto JSON;
  - estado `pendiente` / `resuelto` / `descartado`, y qué ejecución lo cerró y cuándo.
- **Módulo `keywords/registro_errores.py`**, que registra errores sin propagar nunca un fallo propio. Si la base de datos no está disponible, lo escribe por `stderr`.
- **La ingesta registra errores por convocatoria y sigue con la siguiente**, en las etapas `listado`, `descarga`, `upsert`, `scoring` y `embedding`. Un fallo en scoring o embedding sigue sin deshacer el UPSERT.
- **`consultar_convotaria()` devuelve un resultado que distingue los casos**: `ok`, `no_canonica`, `no_existe` y `error`. **BREAKING** (interno): deja de devolver `True`/`False`/`None`. Solo `updateInfo.py` usa el valor.
- **`updateInfo.py` deja de cerrar convocatorias cuando BDNS falla.** Solo cierra con `no_canonica` o `no_existe`, como hacía antes con esos casos.
- **`ingest_documentos.py` registra los errores de cada documento** (etapa `documento`): fallos de descarga o extracción, con su estado HTTP, y documentos sin texto extraíble.
  - Deja de intentar los documentos que acumulan 3 errores pendientes o que tienen uno descartado.
  - Cuando un documento se procesa bien, sus errores pasan a `resuelto`.
  - Usa el mismo `keywords/registro_errores.py` y la misma conexión (`keywords/db.py`) que el resto del robot.
- **Los errores de un documento que ya no existe se descartan.** Cada vez que se re-guarda una convocatoria, `_update_documentos` borra los documentos que BDNS ya no lista y sus errores pasan a `descartado`. Se corrige el caso en que la API devuelve la convocatoria **sin documentos**: hoy no borra nada.
- **`resolverHistorial.py` registra sus errores** (etapa `historial_v9`) y los da por resueltos cuando calcula V9. Su mecanismo actual de reintento (`v9_estado`, `v9_intentos`) no cambia.
- **Tarea nueva `reprocesarErrores.py`.** Vuelve a pedir a BDNS cada convocatoria con errores pendientes en etapas reprocesables, rehace el UPSERT, el scoring y el embedding, y marca resueltos sus errores si todo va bien.
  - Opciones: `--codigo` (una convocatoria), `--limite`, `--max-intentos` y `--dry-run`.
  - Los errores de `listado` no se reprocesan solos: se muestran en el resumen con sus parámetros, para relanzar la tarea de fechas.
  - **Errores de `documento`:** vuelve a pedir a BDNS la convocatoria del documento.
    - Si BDNS ya no lista el documento, se borra y su error queda `descartado`.
    - Si lo sigue listando, el error sigue `pendiente` y `ingest_documentos.py` lo reintenta hasta el tope de 3.
    - Los documentos que llegan al tope se listan en el resumen para revisarlos a mano.
- **Fuera de alcance:**
  - la estandarización con LLM (`estandarizarConvocatorias.py`), que ya guarda sus errores en `convocatoria_estandarizacion`;
  - una tabla de ejecuciones;
  - alertas;
  - purga automática de errores antiguos.

## Capabilities

### New Capabilities
- `registro-errores-procesamiento`: registro trazable de los errores del robot (ingesta, persistencia, scoring, embedding, actualización de estado, historial V9 y documentos) y reproceso de las convocatorias afectadas volviendo a llamar a BDNS.

### Modified Capabilities
<!-- Ninguna: las capacidades existentes (estandarización y su evaluación) no cambian. -->

## Impact

- **Esquema:** tabla nueva `errores_procesamiento` en `migrations/010_errores_procesamiento.sql` y en `schema_init.sql`. No modifica tablas existentes. Antes de aplicarla: aprobación y `pg_dump`.
- **Código:**
  - `keywords/datBBDD.py`: `consultar_convotaria`, `databaseInsert` y `_update_documentos`.
  - `keywords/db.py`: conexión transaccional para la ingesta de documentos, con las mismas variables `DB_*`.
  - `ingest_documentos.py` y su imagen (`docker/Dockerfile.ingesta`, `docker-compose.yml`, `.dockerignore`). La ingesta de documentos ya se trajo de oceano-data a este repo, sin cambios de comportamiento, antes de este change. Deja de usar `OCEANO_DSN`.
  - `keywords/listar_convocatorias.py`.
  - `keywords/scorer.py` y `keywords/embedder.py`: dejan de tragarse la excepción, que se registra en `databaseInsert`.
  - Las tres tareas de carga, `updateInfo.py` y `resolverHistorial.py`.
  - Nuevos `keywords/registro_errores.py` y `reprocesarErrores.py`.
- **Comportamiento:**
  - una ejecución de carga ya no se interrumpe por una convocatoria defectuosa;
  - `updateInfo.py` ya no cierra convocatorias por errores de red;
  - un documento que falla 3 veces deja de intentarse;
  - una convocatoria que BDNS devuelve sin documentos pierde los suyos y sus chunks, y su ficha estandarizada queda pendiente de rehacer.
- **Sin dependencias nuevas.** `scorer.py` sigue 100 % offline.
- **Documentación:** `README.md` y `ARQUITECTURA.md` (tarea nueva y tabla nueva).
