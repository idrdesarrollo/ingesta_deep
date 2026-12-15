# Spec Delta

## MODIFIED Requirements

### Requirement: Registro de cada error
Cada error de las etapas cubiertas SHALL guardarse como una fila nueva en la tabla `errores_procesamiento`, con:
- `etapa`: una de `listado`, `descarga`, `upsert`, `scoring`, `embedding`, `cierre`, `historial_v9`, `documento`, `bloque`, `resumen` u `objetivo`;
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

#### Scenario: Errores repetidos
- **WHEN** la misma convocatoria falla en la descarga en dos ejecuciones distintas
- **THEN** hay dos filas, cada una con el `ejecucion_id` de su ejecución

#### Scenario: Traza larga
- **WHEN** la traza de un error ocupa 20.000 caracteres
- **THEN** la fila guarda sus primeros 8.000 caracteres

## ADDED Requirements

### Requirement: Errores del resumen
`resumirConvocatorias.py` SHALL registrar un error con `etapa = 'resumen'`, `tarea = 'resumirConvocatorias'`, `convocatoria_id`, `codigo_bdns` y, en `contexto`, el modelo y la versión del resumen, cuando falla el resumen de una convocatoria. Que OpenRouter no responda (red, 429 o 5xx tras reintentar) MUST NOT registrarse como error.

Al terminar cada ejecución con escritura, los errores `resumen` pendientes de convocatorias que ya tienen `titulo` SHALL pasar a `resuelto`. Los errores `resumen` MUST NOT cerrarse por ninguna otra vía, y `reprocesarErrores.py` MUST NOT seleccionarlos.

#### Scenario: Resumen que falla y luego funciona
- **WHEN** una convocatoria tiene un error `resumen` pendiente y una ejecución posterior la resume
- **THEN** ese error pasa a `resuelto`

#### Scenario: Reproceso
- **WHEN** una convocatoria solo tiene errores `resumen` pendientes y se ejecuta `reprocesarErrores.py`
- **THEN** no se selecciona ni se pide a BDNS
