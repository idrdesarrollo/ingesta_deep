# Proposal

## Why

Guardar una convocatoria cuesta unos 5,5 s, y la mayor parte no es trabajo sino espera de red. Medido el 2026-11-04 contra la base de datos de desarrollo (`77.237.239.180`), desde la máquina donde corre el robot:

| Pieza | Coste por convocatoria |
|---|---|
| Ida y vuelta a la base de datos | 178 ms por consulta × ~22 consultas ≈ **3,9 s (~70 %)** |
| Detalle en BDNS | ~800 ms |
| Embedding BGE-M3 en CPU | ~760 ms (670 ms en lotes de 32) |

Las ~22 consultas salen de `datBBDD.databaseInsert()`, que procesa las convocatorias de una en una:

- un `SELECT` (y a veces un `INSERT` + `SELECT`) por cada órgano y cada elemento de catálogo, aunque esas tablas son pequeñas y casi no cambian (1.852 órganos y 592 elementos de catálogo);
- un `INSERT` por documento;
- la configuración de scoring se vuelve a leer en cada convocatoria;
- el UPSERT, el scoring, el embedding y el cierre de errores, cada uno con su propia ida y vuelta.

Con `pageSize=10000`, una carga por fechas o la carga completa tarda horas por este motivo. Además, `convRecientes.py` pide el detalle a BDNS de cada convocatoria **antes** de comprobar si ya existe, y luego no hace nada con ella si existía.

## What Changes

- **Cachés en memoria por ejecución** de órganos, catálogos (`catalogo_items`) y configuración activa de scoring. Se cargan una vez al empezar la tarea; solo se va a la base de datos para crear un órgano o un elemento de catálogo que no estaba.
- **Inserción por lotes** en las tareas de carga (`convocatorias.py`, `convRecientes.py`, `convocatoriasFecha.py`, `updateInfo.py` y `reprocesarErrores.py`). Las convocatorias se procesan en lotes de 50:
  - los detalles se piden a BDNS **uno a uno, en secuencia**, igual que hoy (el reproceso mantiene su pausa de 0,5 s entre peticiones);
  - después, por fases y con una sentencia por fase para todo el lote: UPSERT de convocatorias, documentos, scoring, embedding (calculado en lote) y cierre de errores. El orden UPSERT → scoring → embedding se conserva.
- **Aislamiento por convocatoria dentro del lote.** Si la sentencia de una fase falla para el lote, esa fase se repite convocatoria a convocatoria. Solo la que falla queda registrada en `errores_procesamiento` con su etapa; las demás del lote se guardan. Las garantías del registro de errores (`registro-errores-procesamiento`) no cambian.
- **`convRecientes.py` filtra antes de pedir a BDNS:** con una sola consulta descarta las convocatorias del listado que ya existen en la base de datos y solo pide el detalle de las nuevas.
- **`consultar_convotaria()`** se mantiene con la misma firma y los mismos resultados (`ok` / `no_canonica` / `no_existe` / `error`) para una sola convocatoria, como un lote de tamaño 1.
- **Sin cambios de esquema.** `catalogo_items` ya tiene `UNIQUE (tipo, codigo)` y `documentos` ya tiene `idx_docs_conv_url`.
- **Fuera de alcance:**
  - paralelizar las peticiones a BDNS (riesgo de bloqueo de IP);
  - el embedding en GPU;
  - mover el robot al servidor de la base de datos (es la otra palanca, pero no es código);
  - `updateConvoca.py`, `resolverHistorial.py` e `ingest_documentos.py`.

## Capabilities

### New Capabilities
- `insercion-por-lotes`: procesamiento por lotes de las tareas de carga de convocatorias, con cachés por ejecución, fases con una sentencia por lote, aislamiento de errores por convocatoria y filtro previo de existentes en la carga diaria.

### Modified Capabilities
<!-- Ninguna. Los requisitos de registro-errores-procesamiento siguen igual; este cambio se compromete a cumplirlos también en modo lote. -->

## Impact

- **Código:**
  - `keywords/datBBDD.py`: nueva función de procesamiento por lotes; `consultar_convotaria` pasa a usarla con un lote de tamaño 1; catálogos y órganos leen de la caché.
  - `keywords/scorer.py` y `keywords/embedder.py`: se separa el cálculo del guardado, para calcular y guardar un lote entero. El cálculo sigue 100 % offline en `scorer`.
  - `keywords/registro_errores.py`: cierres de errores para varias convocatorias en una sentencia.
  - `convocatorias.py`, `convRecientes.py`, `convocatoriasFecha.py`, `updateInfo.py` y `reprocesarErrores.py`: llaman a la función de lotes en vez de iterar con `consultar_convotaria`.
- **Esquema:** ninguno.
- **Dependencias:** ninguna nueva (`psycopg2.extras.execute_values` ya viene con psycopg2).
- **Riesgo:** una convocatoria que se guarda a medias porque la tarea se interrumpe a mitad de un lote queda como hoy (autocommit por sentencia) y se recupera en la siguiente carga o con el reproceso. Un lote que se interrumpe antes de guardar pierde como máximo 50 detalles ya descargados, que se vuelven a pedir.
- **Tests:** los de `tests/test_datbbdd_errores.py`, `tests/test_tareas_carga.py`, `tests/test_update_info.py` y `tests/test_reprocesar_errores.py` se adaptan a la nueva función; se añaden tests del lote y de su fallback.
