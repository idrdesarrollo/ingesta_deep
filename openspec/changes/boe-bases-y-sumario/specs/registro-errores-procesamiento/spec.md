# Spec Delta

## MODIFIED Requirements

### Requirement: Registro de cada error
Cada error de las etapas cubiertas SHALL guardarse como una fila nueva en la tabla `errores_procesamiento`, con:
- `etapa`: una de `listado`, `descarga`, `upsert`, `anuncio`, `scoring`, `embedding`, `cierre`, `historial_v9`, `documento`, `bloque`, `resumen`, `objetivo`, `procedimiento` (de la sugerencia de procedimiento, retirada el 2026-12-14: sigue permitido en la base, pero ninguna tarea lo registra) o `boe`;
- `tarea`: el script que lo produjo (por ejemplo `convocatoriasFecha`, `updateInfo`, `reprocesarErrores`, `ingest_documentos`, `clasificarBloques`, `resumirConvocatorias`, `boeBases`, `boeSumario`);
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

#### Scenario: Errores repetidos
- **WHEN** la misma convocatoria falla en la descarga en dos ejecuciones distintas
- **THEN** hay dos filas, cada una con el `ejecucion_id` de su ejecución

#### Scenario: Traza larga
- **WHEN** la traza de un error ocupa 20.000 caracteres
- **THEN** la fila guarda sus primeros 8.000 caracteres

#### Scenario: Error al guardar los anuncios
- **WHEN** los anuncios de la convocatoria `123456` no se pueden guardar durante `updateInfo.py`
- **THEN** existe una fila con `etapa = 'anuncio'`, `tarea = 'updateInfo'`, `codigo_bdns = '123456'`, su `convocatoria_id` y `estado = 'pendiente'`

## ADDED Requirements

### Requirement: Errores de la extracción del BOE
`boeBases.py` y `boeSumario.py` SHALL registrar un error con `etapa = 'boe'` y su `tarea` cuando falle una convocatoria o un documento: un XML del BOE que no se puede leer, un documento al que le faltan los datos mínimos (identificador o título) o un fallo al guardarlo. El error lleva:
- en las bases, `convocatoria_id` y `codigo_bdns`;
- en `contexto`, el identificador del BOE o la fecha del sumario, y la vía.

Que el BOE no responda (red, 429 o 5xx tras reintentar), un día sin BOE y un documento o ELI inexistentes MUST NOT registrarse como error.

Tras 3 errores `boe` pendientes de una misma convocatoria o de un mismo identificador del BOE, la tarea SHALL dejar de intentarlo. Al terminar cada ejecución con escritura, SHALL pasar a `resuelto` los errores `boe` pendientes cuyo documento, búsqueda de bases o día de sumario quedó guardado después del error. Los errores `boe` MUST NOT cerrarse por ninguna otra vía, y `reprocesarErrores.py` MUST NOT seleccionarlos.

#### Scenario: Documento con XML roto que luego se arregla
- **WHEN** un documento tiene un error `boe` pendiente y una ejecución posterior lo guarda
- **THEN** ese error pasa a `resuelto`

#### Scenario: Tope de intentos
- **WHEN** una convocatoria tiene 3 errores `boe` pendientes
- **THEN** la tarea de bases no vuelve a buscarla

#### Scenario: BOE caído
- **WHEN** el BOE responde 503 tras los reintentos
- **THEN** no se registra ningún error `boe`
