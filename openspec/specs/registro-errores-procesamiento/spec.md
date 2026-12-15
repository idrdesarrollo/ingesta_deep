# registro-errores-procesamiento Specification

## Purpose

Dejar constancia en la base de datos de cada error que ocurre al traer, guardar, puntuar y actualizar convocatorias y al procesar sus documentos, para saber qué falló, cuándo y en qué ejecución, y poder reprocesar las convocatorias afectadas volviendo a pedirlas a BDNS.

## Requirements

### Requirement: Registro de cada error
Cada error de las etapas cubiertas SHALL guardarse como una fila nueva en la tabla `errores_procesamiento`, con:
- `etapa`: una de `listado`, `descarga`, `upsert`, `anuncio`, `scoring`, `embedding`, `cierre`, `historial_v9`, `documento`, `bloque`, `resumen`, `objetivo` o `procedimiento` (este último, de la sugerencia de procedimiento, retirada el 2026-12-14: sigue permitido en la base, pero ninguna tarea lo registra);
- `tarea`: el script que lo produjo (por ejemplo `convocatoriasFecha`, `updateInfo`, `reprocesarErrores`, `ingest_documentos`, `clasificarBloques`, `resumirConvocatorias`);
- `ejecucion_id`: identificador de la ejecución, igual para todos los errores de una misma ejecución de una tarea;
- `codigo_bdns` y `convocatoria_id` cuando el error es de una convocatoria concreta (`convocatoria_id` vacío si la convocatoria aún no existe en la base de datos);
- `documento_id` cuando el error es de un documento. Se conserva aunque el documento se borre después;
- `tipo_error` (la clase de la excepción o `HTTP <estado>`), `http_status` si lo hay, `mensaje` y `traza`;
- `contexto`: datos para reproducirlo, por ejemplo los parámetros de búsqueda y la página en un error de `listado`;
- `estado = 'pendiente'` (los otros estados son `resuelto` y `descartado`) y la fecha y hora del error.

Cada error SHALL generar su propia fila: los errores repetidos de una misma convocatoria no se sobrescriben. La traza SHALL truncarse a 8.000 caracteres. El registro MUST NOT guardar credenciales ni la cadena de conexión.

#### Scenario: Error en el UPSERT
- **WHEN** el UPSERT de la convocatoria `123456` lanza un error de PostgreSQL durante `convocatoriasFecha.py`
- **THEN** existe una fila con `etapa = 'upsert'`, `tarea = 'convocatoriasFecha'`, `codigo_bdns = '123456'`, `estado = 'pendiente'`, la clase de la excepción, su mensaje y su traza

#### Scenario: Error al guardar los anuncios
- **WHEN** los anuncios de la convocatoria `123456` no se pueden guardar durante `updateInfo.py`
- **THEN** existe una fila con `etapa = 'anuncio'`, `tarea = 'updateInfo'`, `codigo_bdns = '123456'`, su `convocatoria_id` y `estado = 'pendiente'`

#### Scenario: Errores repetidos
- **WHEN** la misma convocatoria falla en la descarga en dos ejecuciones distintas
- **THEN** hay dos filas, cada una con el `ejecucion_id` de su ejecución

#### Scenario: Traza larga
- **WHEN** la traza de un error ocupa 20.000 caracteres
- **THEN** la fila guarda sus primeros 8.000 caracteres

### Requirement: Registrar nunca interrumpe el proceso
Si guardar un error falla (por ejemplo porque la base de datos no responde), el error original y el fallo al registrarlo SHALL escribirse por la salida de error y la tarea SHALL continuar como si se hubiera registrado.

#### Scenario: Base de datos caída al registrar
- **WHEN** falla una convocatoria y el INSERT en `errores_procesamiento` lanza una excepción
- **THEN** ambos errores aparecen en la salida de error y la tarea sigue con la siguiente convocatoria

### Requirement: La carga continúa tras el error de una convocatoria
En `convocatorias.py`, `convRecientes.py`, `convocatoriasFecha.py`, `updateInfo.py` y `reprocesarErrores.py`, un error al descargar, guardar, puntuar o calcular el embedding de una convocatoria SHALL registrarse y la tarea SHALL continuar con la siguiente. Un error en `scoring` o `embedding` MUST NOT deshacer el UPSERT ya hecho, y un error en `scoring` MUST NOT impedir que se intente el `embedding`.

#### Scenario: Una convocatoria defectuosa en medio de la carga
- **WHEN** una carga de 50 convocatorias encuentra un error de `upsert` en la número 10
- **THEN** se registra el error y las convocatorias 11 a 50 se procesan

#### Scenario: Error de scoring
- **WHEN** el scoring de una convocatoria lanza una excepción
- **THEN** la fila de `convocatorias` queda guardada, se registra un error con `etapa = 'scoring'` y se calcula el embedding

### Requirement: Clasificación de la respuesta de BDNS
Al pedir el detalle de una convocatoria a BDNS, el resultado SHALL ser uno de:
- `ok`: respuesta 200 con tipo de convocatoria canónico, y guardado en la base de datos;
- `no_canonica`: respuesta 200 con un tipo de convocatoria no canónico (no se guarda y no es un error);
- `no_existe`: respuesta 204 (no es un error);
- `error`: cualquier otro estado HTTP, o excepciones en todos los intentos de petición. SHALL registrarse con `etapa = 'descarga'` y, si lo hay, el `http_status`.

Un fallo en el guardado, el scoring o el embedding de una convocatoria descargada también SHALL dar el resultado `error`.

#### Scenario: BDNS responde 500
- **WHEN** BDNS responde 500 al pedir la convocatoria `123456`
- **THEN** el resultado es `error` y hay una fila con `etapa = 'descarga'`, `http_status = 500` y `codigo_bdns = '123456'`

#### Scenario: Sin red en todos los intentos
- **WHEN** las cinco peticiones de una convocatoria lanzan una excepción de conexión
- **THEN** el resultado es `error` y se registra una sola fila con `etapa = 'descarga'` y la última excepción

#### Scenario: Convocatoria no canónica
- **WHEN** BDNS devuelve una convocatoria de un tipo no canónico
- **THEN** el resultado es `no_canonica` y no se registra ningún error

### Requirement: updateInfo no cierra convocatorias por errores
`updateInfo.py` SHALL marcar una convocatoria como `Cerrada` solo cuando el resultado de BDNS sea `no_canonica` o `no_existe`. Con resultado `error` MUST NOT cambiar su `estado_vigencia`; el error queda registrado.

#### Scenario: BDNS caído durante updateInfo
- **WHEN** `updateInfo.py` refresca una convocatoria `Abierta` y BDNS no responde
- **THEN** la convocatoria sigue `Abierta` y hay un error pendiente con `etapa = 'descarga'` y `tarea = 'updateInfo'`

#### Scenario: Convocatoria que ya no existe
- **WHEN** BDNS responde 204 a una convocatoria `Abierta`
- **THEN** la convocatoria pasa a `Cerrada` y no se registra ningún error

### Requirement: Errores del listado
Si falla una petición del listado de convocatorias de BDNS (la búsqueda paginada), SHALL registrarse un error con `etapa = 'listado'`, sin convocatoria, y con los parámetros de búsqueda y el número de página en `contexto`. La tarea SHALL procesar las convocatorias de las páginas que sí se obtuvieron. Si falla la primera petición, la tarea SHALL terminar sin procesar convocatorias y sin lanzar una excepción no controlada.

#### Scenario: Falla una página
- **WHEN** la página 3 de 10 del listado responde 503
- **THEN** se registra un error de `listado` con la página 3 y los parámetros, y se procesan las convocatorias de las otras 9 páginas

#### Scenario: Falla la primera petición
- **WHEN** la primera petición del listado responde 500
- **THEN** se registra un error de `listado` y la tarea termina sin `NameError` ni otra excepción

### Requirement: Errores al cerrar convocatorias vencidas
En `updateConvoca.py` y en el cierre que hace `updateInfo.py`, un error al marcar una convocatoria como `Cerrada` SHALL registrarse con `etapa = 'cierre'`, y la tarea SHALL continuar con la siguiente.

#### Scenario: Fallo al cerrar una convocatoria
- **WHEN** el UPDATE que cierra una convocatoria lanza una excepción
- **THEN** se registra un error de `cierre` con su `convocatoria_id` y se revisan las convocatorias restantes

### Requirement: Errores del historial V9
Cuando `resolverHistorial.py` no puede obtener el historial de una convocatoria, SHALL registrar un error con `etapa = 'historial_v9'`, además de su marca actual en `scoring_results`. Cuando después calcula V9 para esa convocatoria, SHALL marcar como resueltos sus errores pendientes de `historial_v9`. Su reintento propio por `v9_estado` y `v9_intentos` no cambia.

#### Scenario: Historial resuelto tras un error
- **WHEN** una convocatoria tiene un error pendiente de `historial_v9` y una ejecución posterior calcula su V9
- **THEN** ese error pasa a `estado = 'resuelto'`

### Requirement: Errores de documentos
`ingest_documentos.py` SHALL registrar un error con `etapa = 'documento'`, `tarea = 'ingest_documentos'`, `documento_id`, `convocatoria_id` y `codigo_bdns` cuando:
- falla la descarga del documento, con `http_status` si BDNS respondió con un estado HTTP de error;
- falla la extracción de texto o el OCR con una excepción;
- el documento no tiene texto extraíble (`tipo_error = 'SinTextoExtraible'`).

`contexto` SHALL incluir la url y el nombre del documento. Tras registrar el error, la ingesta SHALL seguir con el documento siguiente.

La ingesta MUST NOT seleccionar un documento que tenga 3 o más errores `documento` pendientes o algún error `documento` descartado. Cuando un documento se procesa con éxito, sus errores `documento` pendientes SHALL pasar a `resuelto`.

#### Scenario: Documento que ya no existe en su URL
- **WHEN** la descarga del documento `555` responde 404
- **THEN** hay una fila con `etapa = 'documento'`, `documento_id = 555`, `http_status = 404` y la url en `contexto`, y la ingesta procesa el documento siguiente

#### Scenario: PDF sin texto
- **WHEN** un documento no da texto ni con OCR
- **THEN** se registra un error `documento` con `tipo_error = 'SinTextoExtraible'`

#### Scenario: Tope de intentos de un documento
- **WHEN** un documento acumula 3 errores `documento` pendientes
- **THEN** las ejecuciones siguientes de la ingesta no lo seleccionan ni lo cuentan para `MAX_DOCS`

#### Scenario: Documento que vuelve a funcionar
- **WHEN** un documento con 2 errores pendientes se descarga y trocea con éxito
- **THEN** sus chunks se guardan y sus 2 errores pasan a `resuelto`

### Requirement: Documentos que desaparecen de BDNS
Cada vez que una convocatoria se re-guarda con un detalle canónico de BDNS, los documentos que BDNS ya no lista SHALL borrarse, también cuando BDNS la devuelve sin ningún documento. Sus errores `documento` pendientes SHALL pasar a `descartado`.

#### Scenario: El documento ya no está en la API
- **WHEN** una convocatoria con un error pendiente en su documento `555` se re-guarda y BDNS ya no lista ese documento
- **THEN** el documento `555` y sus chunks se borran y su error pasa a `descartado`

#### Scenario: BDNS devuelve la convocatoria sin documentos
- **WHEN** una convocatoria con 2 documentos se re-guarda y el detalle de BDNS no trae ninguno
- **THEN** se borran sus 2 documentos

### Requirement: Resolución de errores
Los errores pendientes de una convocatoria en las etapas reprocesables (`descarga`, `upsert`, `anuncio`, `scoring` y `embedding`) SHALL cerrarse, con la fecha y el `ejecucion_id` que los cerró, cuando esa convocatoria se procese después en cualquier tarea de carga o en el reproceso:
- con resultado `ok`, pasan a `estado = 'resuelto'`;
- con resultado `no_existe` o `no_canonica`, pasan a `estado = 'descartado'`, porque ya no hay nada que reprocesar. También pasan a `descartado` los errores `documento` de esa convocatoria.

Los errores de `listado`, `cierre`, `historial_v9`, `bloque`, `resumen` y `objetivo` MUST NOT cerrarse por esta vía. Los errores `documento` MUST NOT pasar a `resuelto` por esta vía: solo los cierra la ingesta al procesar el documento, o el borrado del documento.

#### Scenario: Re-guardar no arregla el documento
- **WHEN** una convocatoria con un error pendiente en un documento que BDNS sigue listando se procesa con resultado `ok`
- **THEN** el error del documento sigue `pendiente`

#### Scenario: La carga diaria arregla una convocatoria
- **WHEN** una convocatoria con un error pendiente de `upsert` se procesa con resultado `ok` en `convocatoriasFecha.py`
- **THEN** su error pasa a `resuelto` con el `ejecucion_id` de esa ejecución

#### Scenario: La revisión arregla los anuncios
- **WHEN** una convocatoria con un error pendiente de `anuncio` se revisa con resultado `ok`
- **THEN** su error pasa a `resuelto`

#### Scenario: La convocatoria desaparece de BDNS
- **WHEN** una convocatoria con un error pendiente de `descarga` se procesa después y BDNS responde 204
- **THEN** su error pasa a `descartado`

#### Scenario: Procesada otra vez con error
- **WHEN** una convocatoria con un error pendiente vuelve a fallar
- **THEN** el error anterior sigue `pendiente` y se añade una fila nueva

### Requirement: Reproceso de convocatorias con errores
`python reprocesarErrores.py` SHALL seleccionar las convocatorias distintas (`codigo_bdns`) con errores pendientes en etapas reprocesables (`descarga`, `upsert`, `anuncio`, `scoring`, `embedding`), o con errores `documento` pendientes en documentos que no han llegado al tope de 3. Por cada una SHALL volver a pedirla a BDNS y procesarla como hace la carga, aunque la convocatoria ya exista. Eso incluye el atajo de las convocatorias sin cambios en BDNS; una convocatoria cuyo UPSERT se hizo y que falló después no tiene huella, así que se procesa por completo. Con resultado `ok`, sus errores de etapas reprocesables SHALL resolverse.

Antes de llamar a BDNS, el reproceso SHALL:
- pasar a `descartado` los errores `documento` pendientes de documentos que ya no existen;
- pasar a `resuelto` los de documentos que ya tienen chunks.

Opciones:
- `--codigo <codigo_bdns>`: reprocesa solo esa convocatoria.
- `--limite <N>` (por defecto 200): máximo de convocatorias por ejecución, empezando por las de error más antiguo.
- `--max-intentos <N>` (por defecto 3): se omiten las convocatorias que acumulan ya N errores pendientes producidos por el propio reproceso. Con `--codigo` no se aplica.
- `--dry-run`: lista lo que se reprocesaría sin llamar a BDNS ni escribir nada.

Al terminar SHALL imprimir un resumen con:
- las convocatorias reprocesadas, resueltas, que siguen con error, `no_existe`, `no_canonica` y omitidas por intentos;
- los errores `documento` descartados y los que siguen pendientes.

También SHALL listar, porque no se reprocesan automáticamente:
- los errores de `listado` pendientes, con sus parámetros;
- los documentos agotados (3 o más errores `documento` pendientes), con su url y su último error.

#### Scenario: Reproceso con éxito
- **WHEN** una convocatoria tiene un error pendiente de `descarga` y al reprocesarla BDNS responde 200 con tipo canónico
- **THEN** se procesa como en la carga (por completo, o solo se anota la revisión si su huella no ha cambiado), y su error pasa a `resuelto`

#### Scenario: Reproceso tras un fallo de embedding
- **WHEN** una convocatoria tiene un error pendiente de `embedding` y BDNS no ha cambiado su detalle
- **THEN** se guarda, se puntúa y se calcula su embedding, y su error pasa a `resuelto`

#### Scenario: Sigue fallando
- **WHEN** al reprocesar una convocatoria BDNS vuelve a responder 500
- **THEN** se registra un error nuevo con `tarea = 'reprocesarErrores'` y el anterior sigue `pendiente`

#### Scenario: Tope de intentos
- **WHEN** una convocatoria acumula 3 errores pendientes de `reprocesarErrores` y se ejecuta con `--max-intentos 3`
- **THEN** no se pide a BDNS y cuenta como omitida por intentos en el resumen

#### Scenario: Ya no existe en BDNS
- **WHEN** al reprocesar una convocatoria BDNS responde 204
- **THEN** sus errores pasan a `descartado`, no se registra un error nuevo, cuenta como `no_existe` en el resumen y no vuelve a seleccionarse

#### Scenario: Documento que BDNS ya no lista
- **WHEN** una convocatoria tiene un error `documento` pendiente y, al reprocesarla, BDNS ya no lista ese documento
- **THEN** el documento se borra, su error pasa a `descartado` y cuenta como descartado en el resumen

#### Scenario: Documento que BDNS sigue listando
- **WHEN** al reprocesar la convocatoria BDNS sigue listando el documento con error
- **THEN** no se registra un error nuevo, el error sigue `pendiente` y la próxima ingesta vuelve a intentar el documento

#### Scenario: Documento agotado
- **WHEN** un documento tiene 3 errores `documento` pendientes
- **THEN** su convocatoria no se selecciona por ese documento y el documento aparece en la lista de agotados del resumen

#### Scenario: Simulación
- **WHEN** se ejecuta con `--dry-run`
- **THEN** se listan las convocatorias que se reprocesarían, sin peticiones a BDNS y sin cambios en la base de datos

### Requirement: Resumen de errores al terminar cada tarea
Cada tarea cubierta SHALL imprimir al terminar su `ejecucion_id` y el número de errores que registró, para poder consultarlos en `errores_procesamiento`.

#### Scenario: Fin de una carga
- **WHEN** termina `convocatoriasFecha.py` habiendo registrado 2 errores
- **THEN** la salida incluye su `ejecucion_id` y "2 errores registrados"

#### Scenario: Fin de la ingesta de documentos
- **WHEN** termina `ingest_documentos.py` habiendo registrado 5 errores de documentos
- **THEN** la salida incluye su `ejecucion_id` y "5 errores registrados"

### Requirement: Errores del resumen
`resumirConvocatorias.py` SHALL registrar un error con `etapa = 'resumen'`, `tarea = 'resumirConvocatorias'`, `convocatoria_id`, `codigo_bdns` y, en `contexto`, el modelo y la versión del resumen, cuando falla el resumen de una convocatoria, tanto el primero como al rehacerlo porque cambiaron sus datos clave. Que OpenRouter no responda (red, 429 o 5xx tras reintentar) MUST NOT registrarse como error.

Al terminar cada ejecución con escritura, los errores `resumen` pendientes de convocatorias que ya tienen `titulo` y cuya huella de datos clave está al día SHALL pasar a `resuelto`. Los errores `resumen` MUST NOT cerrarse por ninguna otra vía, y `reprocesarErrores.py` MUST NOT seleccionarlos.

#### Scenario: Resumen que falla y luego funciona
- **WHEN** una convocatoria tiene un error `resumen` pendiente y una ejecución posterior la resume
- **THEN** ese error pasa a `resuelto`

#### Scenario: Falla al rehacer una ya resumida
- **WHEN** una convocatoria con título cambia de presupuesto y falla al rehacer su resumen
- **THEN** su error `resumen` sigue `pendiente` al terminar la ejecución

#### Scenario: Reproceso
- **WHEN** una convocatoria solo tiene errores `resumen` pendientes y se ejecuta `reprocesarErrores.py`
- **THEN** no se selecciona ni se pide a BDNS
