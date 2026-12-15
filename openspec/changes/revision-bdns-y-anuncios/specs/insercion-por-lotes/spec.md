# Spec Delta

## ADDED Requirements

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

## MODIFIED Requirements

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
