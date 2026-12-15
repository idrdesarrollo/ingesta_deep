# insercion-por-lotes Specification

## Purpose

Reducir el tiempo de carga de convocatorias guardándolas por lotes, con pocas idas y vueltas a la base de datos por lote, sin cambiar lo que se guarda ni cómo se registran y cierran los errores de cada convocatoria.

## Requirements

### Requirement: Carga por lotes
`convocatorias.py`, `convRecientes.py`, `convocatoriasFecha.py`, `updateInfo.py` y `reprocesarErrores.py` SHALL procesar las convocatorias en lotes de hasta 50.

Para cada convocatoria, el resultado de procesarla dentro de un lote SHALL ser el mismo que procesarla sola:
- las mismas filas en `convocatorias`, `documentos` y `scoring_results`, y el mismo embedding salvo redondeo numérico (similitud coseno ≥ 0,9999 con el calculado solo);
- el mismo resultado (`ok`, `no_canonica`, `no_existe` o `error`);
- los mismos errores registrados y cerrados en `errores_procesamiento`.

#### Scenario: Carga de 120 convocatorias
- **WHEN** una carga por fechas trae 120 convocatorias canónicas
- **THEN** se procesan en 3 lotes (50, 50 y 20) y las 120 quedan guardadas, puntuadas y con embedding

#### Scenario: Mismo resultado que de una en una
- **WHEN** se procesa la misma convocatoria sola y dentro de un lote de 50
- **THEN** su fila de `convocatorias`, sus documentos y su fila vigente de `scoring_results` son iguales en ambos casos, y sus embeddings tienen similitud coseno ≥ 0,9999

#### Scenario: Resultado por convocatoria
- **WHEN** `updateInfo.py` procesa un lote en el que BDNS responde 204 a una convocatoria
- **THEN** solo esa convocatoria pasa a `Cerrada`, igual que si se hubiera procesado sola

### Requirement: Pocas consultas por lote
Al guardar un lote cuyos órganos y elementos de catálogo ya existen, el número de sentencias a la base de datos SHALL ser independiente del número de convocatorias del lote, sin contar las sentencias del registro de errores de las convocatorias que fallan. Crear un órgano o un elemento de catálogo nuevo SHALL añadir como máximo dos sentencias por cada uno, y solo la primera vez que aparece en la ejecución.

Los órganos, los elementos de catálogo y la configuración activa de scoring SHALL leerse de la base de datos una sola vez por ejecución de la tarea. Todas las convocatorias puntuadas en una ejecución SHALL usar la misma configuración (el mismo `pesos_snapshot`).

#### Scenario: Lote de 50 sin catálogos nuevos
- **WHEN** se guarda un lote de 50 convocatorias cuyos órganos y catálogos ya existen
- **THEN** el número de sentencias es el mismo que para un lote de 5 en las mismas condiciones

#### Scenario: Órgano nuevo repetido en la ejecución
- **WHEN** 10 convocatorias de una ejecución pertenecen a un órgano que no existía
- **THEN** el órgano se inserta una sola vez y las 10 convocatorias quedan con el mismo `organo_id`

#### Scenario: Configuración de scoring estable
- **WHEN** la configuración activa de scoring cambia en la base de datos a mitad de una ejecución
- **THEN** todas las convocatorias de esa ejecución se puntúan con la configuración leída al empezar

### Requirement: Peticiones a BDNS de una en una
Los detalles de las convocatorias de un lote SHALL pedirse a BDNS de uno en uno, sin peticiones simultáneas. El reproceso SHALL mantener su pausa de 0,5 s entre peticiones. Cada petición conserva los 5 intentos, el `timeout` de 60 s y la clasificación de la respuesta de BDNS.

#### Scenario: Ninguna petición concurrente
- **WHEN** se procesa un lote de 50 convocatorias
- **THEN** BDNS recibe 50 peticiones de detalle, cada una después de terminar la anterior

#### Scenario: Pausa del reproceso
- **WHEN** `reprocesarErrores.py` reprocesa 3 convocatorias
- **THEN** hay una pausa de 0,5 s entre cada dos peticiones a BDNS

### Requirement: Aislamiento de errores dentro del lote
El fallo de una convocatoria al guardarla, guardar sus anuncios, puntuarla o calcular su embedding MUST NOT impedir que se guarden, puntúen y calculen las demás convocatorias del lote. La convocatoria que falla SHALL registrarse con su etapa (`upsert`, `anuncio`, `scoring` o `embedding`) y su resultado SHALL ser `error`.

Se conserva el orden por convocatoria:
- una convocatoria solo guarda sus anuncios, se puntúa y se le calcula el embedding si su UPSERT y sus documentos se hicieron;
- un fallo de sus anuncios MUST NOT impedir su scoring ni su embedding;
- un fallo de su scoring MUST NOT impedir su embedding;
- un fallo en anuncios, scoring o embedding MUST NOT deshacer su UPSERT.

#### Scenario: Una convocatoria del lote no se puede guardar
- **WHEN** en un lote de 50 la convocatoria número 10 hace fallar el UPSERT
- **THEN** las otras 49 quedan guardadas, puntuadas y con embedding, y hay un error de `upsert` solo para la número 10

#### Scenario: Una convocatoria del lote no se puede puntuar
- **WHEN** en un lote el scoring de una convocatoria lanza una excepción
- **THEN** esa convocatoria queda guardada y con embedding, se registra un error de `scoring` solo para ella y las demás quedan puntuadas

#### Scenario: Falla el embedding de una
- **WHEN** en un lote el embedding de una convocatoria falla
- **THEN** se registra un error de `embedding` solo para ella y las demás del lote tienen su embedding

#### Scenario: Fallan los anuncios de una
- **WHEN** en un lote los anuncios de una convocatoria no se pueden guardar
- **THEN** se registra un error de `anuncio` solo para ella, esa convocatoria queda puntuada y con embedding, su resultado es `error` y las demás guardan sus anuncios

#### Scenario: Errores de descarga en el lote
- **WHEN** BDNS responde 500 a 2 convocatorias de un lote de 50
- **THEN** se registran 2 errores de `descarga` y las otras 48 se guardan

### Requirement: La carga diaria no pide lo que ya tiene
`convRecientes.py` SHALL comprobar con una consulta por lote qué convocatorias del listado ya existen en la base de datos y MUST NOT pedir a BDNS el detalle de esas. Su resultado sigue siendo `ok` y no se escribe nada para ellas.

#### Scenario: Listado con convocatorias ya guardadas
- **WHEN** el listado del día trae 100 convocatorias y 90 ya existen en la base de datos
- **THEN** se piden a BDNS solo los detalles de las 10 nuevas

### Requirement: Interrupción a mitad de lote
Si una tarea se interrumpe a mitad de un lote, las convocatorias cuyas fases ya se guardaron SHALL quedar guardadas. Las que no llegaron a guardarse SHALL poder procesarse en una ejecución posterior de la carga o del reproceso, sin intervención manual.

#### Scenario: Corte después del UPSERT del lote
- **WHEN** la tarea se interrumpe después de guardar las convocatorias de un lote y antes de puntuarlas
- **THEN** las convocatorias quedan guardadas sin scoring nuevo y la siguiente carga que las procese las puntúa

### Requirement: Convocatorias sin cambios en BDNS
Cada convocatoria guardada SHALL llevar la huella (`bdns_hash`) del último detalle de BDNS que se procesó por completo: sha256 del JSON de detalle sin el campo `advertencia`, con las claves ordenadas. La huella SHALL guardarse solo cuando la convocatoria termina con resultado `ok` (UPSERT, documentos, anuncios, scoring y embedding hechos). Si su UPSERT se hace y una fase posterior falla, la huella SHALL quedar vacía, para que el siguiente proceso la haga completa.

Cuando una tarea de carga descarga una convocatoria canónica cuya huella coincide con la guardada, MUST NOT reescribir su fila de `convocatorias`, sus documentos, sus anuncios, su scoring ni su embedding. Su resultado SHALL ser `ok` y sus errores pendientes de etapas reprocesables SHALL resolverse como con cualquier `ok`.

#### Scenario: BDNS no ha cambiado nada
- **WHEN** se revisa una convocatoria cuyo detalle de BDNS es idéntico al último procesado, salvo el texto de `advertencia`
- **THEN** no se crea una fila nueva de `scoring_results`, su V9 no vuelve a `pendiente`, su embedding y su `updated_at` no cambian, y su resultado es `ok`

#### Scenario: BDNS cambia la fecha de fin
- **WHEN** se revisa una convocatoria y BDNS trae otra `fechaFinSolicitud`
- **THEN** se procesa por completo (UPSERT, documentos, anuncios, scoring y embedding) y se guarda la huella nueva

#### Scenario: Primera revisión
- **WHEN** se revisa una convocatoria sin huella guardada
- **THEN** se procesa por completo y queda con su huella

#### Scenario: Falla el embedding
- **WHEN** una convocatoria con cambios se guarda pero su embedding falla
- **THEN** su huella queda vacía y la siguiente revisión la procesa por completo aunque BDNS no haya vuelto a cambiar

### Requirement: El UPSERT guarda todos los campos de BDNS
Al volver a guardar una convocatoria existente, SHALL actualizarse cada columna que la carga rellena desde BDNS:
- `codigo_bdns`, `numero_convocatoria`, `organo_id`;
- `descripcion`, `descripcion_leng`, `tipo_convocatoria`, `sede_electronica`;
- `presupuesto_total`, `fecha_recepcion`;
- las fechas y textos de plazo, `abierto_indefinido` y `estado_vigencia`;
- `bases_reguladoras`, `url_bases_reguladoras`;
- `publica_diario_oficial`, `ayuda_estado`;
- `finalidad_id`, `reglamento_id`;
- y los cinco arrays de catálogo.

MUST NOT cambiar `id`, `fuente`, `procesada` ni `created_at`.

#### Scenario: BDNS corrige las bases reguladoras
- **WHEN** se vuelve a guardar una convocatoria y BDNS trae otra `urlBasesReguladoras`
- **THEN** la fila de `convocatorias` guarda la url nueva

#### Scenario: Campo que BDNS vacía
- **WHEN** BDNS deja de dar `sedeElectronica` en una convocatoria que la tenía
- **THEN** la columna `sede_electronica` queda NULL
