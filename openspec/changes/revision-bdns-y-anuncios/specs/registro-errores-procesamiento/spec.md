# Spec Delta

## MODIFIED Requirements

### Requirement: Registro de cada error
Cada error de las etapas cubiertas SHALL guardarse como una fila nueva en la tabla `errores_procesamiento`, con:
- `etapa`: una de `listado`, `descarga`, `upsert`, `anuncio`, `scoring`, `embedding`, `cierre`, `historial_v9`, `documento`, `bloque`, `resumen` u `objetivo`;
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
