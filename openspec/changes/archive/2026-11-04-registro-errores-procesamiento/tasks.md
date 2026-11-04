# Tasks

## 1. Esquema

- [x] 1.1 Crear `migrations/010_errores_procesamiento.sql`: cabecera, `BEGIN`/`COMMIT`, `IF NOT EXISTS`, `CHECK` de las 8 etapas y del estado, FK `ON DELETE SET NULL`, `documento_id INTEGER` sin FK, los 4 índices (dos parciales) y `DO $$` de verificación. Añadir la misma tabla a `schema_init.sql`. Verificar en una base de datos desechable (`createdb` temporal + `schema_init.sql`) que la migración se ejecuta dos veces sin error, que la verificación imprime OK y que un INSERT con etapa o estado fuera de la lista falla
- [x] 1.2 Con aprobación explícita del usuario y tras `pg_dump`, aplicar la migración 010 a la base de datos local. Verificar con `\d errores_procesamiento`

## 2. Módulo de registro

- [x] 2.1 Crear `keywords/registro_errores.py` con:
  - `MAX_INTENTOS_DOCUMENTO = 3`;
  - `Ejecucion(db, tarea)`: `id` UUID4, contador, `registrar` (excepción o texto con `tipo_error`, `documento_id`, traza truncada a 8.000, contexto JSON);
  - `cerrar_pendientes(codigo_bdns, estado)`: con `resuelto`, solo las etapas reprocesables; con `descartado`, también `documento`;
  - `cerrar_documento(documento_id)`, `descartar_documentos_borrados(convocatoria_id=None)`, `cerrar_historial(convocatoria_id)` y `resumen()`.

  Verificar con `tests/test_registro_errores.py` usando una base de datos falsa:
  - campos del INSERT a partir de una excepción real, y a partir de un texto con `tipo_error`;
  - truncado de la traza;
  - un INSERT que lanza excepción no se propaga y escribe ambos errores en `stderr`;
  - `cerrar_pendientes(…, 'resuelto')` no toca `documento`, `listado`, `cierre` ni `historial_v9`, y solo afecta a `estado = 'pendiente'`;
  - `descartar_documentos_borrados` solo descarta los de documentos que ya no existen;
  - el contador y el texto del resumen
- [x] 2.2 `keywords/db.py`: añadir `conectar_transaccional()` (mismas `DB_*`, autocommit apagado, devuelve la conexión psycopg2) y `sslmode` si existe `DB_SSLMODE`. Verificar con `tests/test_db.py`: autocommit apagado, `sslmode` solo cuando la variable existe, y `conectar()` sin cambios

## 3. Ingesta: descarga, persistencia, scoring y embedding

- [x] 3.1 Quitar el `try/except` con `print` de `scorer.calcular_y_guardar` y `embedder.calcular_y_guardar`, para que propaguen, y actualizar sus docstrings. En `databaseInsert`, llamar a cada uno en su propio `try/except` que registra `scoring` o `embedding`. Devolver `True`, `False` o `None` (omitida en `Recientes`). Verificar con `tests/test_datbbdd_errores.py`:
  - si falla el scoring, se registra `scoring`, se llama al embedding y devuelve `False`;
  - si va todo bien, devuelve `True`;
  - `Recientes` con convocatoria existente devuelve `None`
- [x] 3.2 Cambiar `consultar_convotaria(codigo, db, tipe, ejecucion)` para que devuelva `ok`, `no_canonica`, `no_existe` o `error`: `timeout=60`, 5 intentos ante excepción, registro de `descarga` con `http_status`, `databaseInsert` envuelto con registro de `upsert`, y cierre según la tabla de la decisión 14 del design:
  - `resuelto` con `True`, `descartado` con `no_canonica`/`no_existe`, nada con `None`;
  - `descartar_documentos_borrados(convocatoria_id)` con `True` o `False`.

  Verificar con tests que simulan `requests.get` y cubren los escenarios de la spec:
  - 500 → `error` con `http_status = 500`;
  - 5 excepciones → una sola fila;
  - no canónica sin registro, y 204 → `descartado`;
  - excepción en el UPSERT → `upsert` y `error`, y no se descartan errores de documentos;
  - éxito → `resuelto`, y se llama a `descartar_documentos_borrados`
- [x] 3.3 Cambiar `traer_convocatorias(params, ejecucion)`: lista inicializada, `timeout=60`, registro de `listado` con params y página, y devolver `[]` si falla la primera petición. Verificar con tests: falla la página 3 de 10 (se devuelven las otras 9 y hay un registro con `pagina = 3`) y falla la primera (`[]` sin excepción)
- [x] 3.4 Actualizar `convocatorias.py`, `convRecientes.py` y `convocatoriasFecha.py` para que creen una `Ejecucion`, la pasen al listado y a cada `consultar_convotaria`, e impriman `resumen()` en un `finally`. Verificar con un test de `convocatoriasFecha.ejecutar_busqueda` con dependencias simuladas: una convocatoria que lanza en medio no impide procesar las siguientes, y el resumen sale por consola

- [x] 3.5 `_update_documentos`: con la lista de documentos vacía o ausente, borrar todos los documentos de la convocatoria en vez de salir. Verificar con un test de base de datos falsa: lista vacía → `DELETE … WHERE convocatoria_id = %s`, y lista con documentos → mismo comportamiento que hoy (`DELETE … <> ALL` + `INSERT … ON CONFLICT DO NOTHING`)

## 4. Tareas de actualización e historial

- [x] 4.1 `updateInfo.py`: cerrar solo con `no_canonica`/`no_existe`, registrar `cierre` si falla `update_date`, y `Ejecucion` + resumen. `updateConvoca.py`: `try/except` por fila con `cierre`, `Ejecucion` + resumen. Verificar con tests: con `error`, `update_date` no se llama; con `no_existe` sí; un fallo de `update_date` se registra y sigue con la siguiente fila
- [x] 4.2 `resolverHistorial.py`: registrar `historial_v9` en `_marcar_error` y llamar a `cerrar_historial` al calcular V9. `Ejecucion` + resumen. Verificar con tests de `_resolver_fila` con base de datos falsa: un `HistorialBDNSError` registra la fila y el éxito cierra los pendientes de `historial_v9` de esa convocatoria

## 5. Reproceso

- [x] 5.1 Crear `reprocesarErrores.py` con `--codigo`, `--limite` (200), `--max-intentos` (3) y `--dry-run`:
  - limpieza inicial sin BDNS (no con `--dry-run`): `descartar_documentos_borrados()` y `resuelto` para los errores `documento` de documentos que ya tienen chunks;
  - selección agrupada por `codigo_bdns`, con el tope de intentos (salvo con `--codigo`), más las convocatorias con errores `documento` por debajo de `MAX_INTENTOS_DOCUMENTO`;
  - modo `Reproceso`, con 0,5 s entre convocatorias;
  - resumen por resultado y omitidas, más los errores `documento` descartados y los que siguen pendientes;
  - listado de los errores de `listado` pendientes y de los documentos agotados.

  Verificar con `tests/test_reprocesar_errores.py`:
  - la consulta de selección respeta el tope y `--codigo` lo ignora;
  - una convocatoria con solo un error `documento` por debajo del tope se selecciona, y una con el documento agotado no;
  - `--dry-run` no llama a `consultar_convotaria` ni hace la limpieza inicial;
  - los contadores del resumen salen de los resultados `ok`/`error`/`no_existe`/`no_canonica`
- [x] 5.2 Documentar en `README.md` (comando, opciones, cuándo usarlo y la consulta para reintentar a mano un documento agotado) y en `ARQUITECTURA.md` (tabla `errores_procesamiento`, etapas, ciclo de los errores `documento` y flujo de reproceso). Verificar que las opciones documentadas coinciden con `python reprocesarErrores.py --help`

## 6. Ingesta de documentos (`ingest_documentos.py`, docker)

- [x] 6.1 `ingest_documentos.py`:
  - conexiones con `keywords/db.py` (`conectar()` para el registro y `conectar_transaccional()` para los chunks), sin `OCEANO_DSN`;
  - `Ejecucion(db, 'ingest_documentos')`;
  - consulta con `c.codigo_bdns` y exclusión de documentos agotados o descartados;
  - registro `documento` ante excepción (con `http_status` de `requests.HTTPError`) y ante "sin texto";
  - `cerrar_documento` tras el commit;
  - `resumen()` en un `finally`.

  Sacar la lógica de `procesar()` que no depende de torch/fitz (la consulta de selección y el manejo de un documento con descarga, extracción y embedding inyectados) a funciones testeables. Verificar con `tests/test_ingest_documentos.py`, con conexión falsa y funciones simuladas:
  - un 404 registra `documento` con `http_status = 404` y sigue con el siguiente;
  - "sin texto" registra `SinTextoExtraible`;
  - el éxito hace commit de los chunks y luego cierra los errores;
  - un fallo al registrar no corta el bucle;
  - la consulta excluye agotados y descartados.

  Los tests no deben importar fitz, torch ni sentence-transformers, que no están en el `.venv`: importarlos dentro de las funciones que los usan, o simularlos.
- [x] 6.2 Imagen: `docker/Dockerfile.ingesta` copia también `keywords/db.py` y `keywords/registro_errores.py`. Añadirlos a la lista blanca de `.dockerignore`. `docker-compose.yml` pasa `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` y `DB_SSLMODE` en vez de `OCEANO_DSN`. Verificar con `docker compose build ingesta` y con `docker compose run --rm -e MAX_DOCS=5 ingesta`, que debe terminar con su línea de resumen

## 7. Verificación de integración

- [x] 7.1 Ejecutar `python -m unittest discover -s tests` y verificar que pasan todos los tests, nuevos y existentes
- [ ] 7.2 Contra la base de datos local con la migración aplicada, provocar un error real:
  1. Lanzar `convocatoriasFecha.py` con un rango de un día, con la URL de detalle de `datBBDD` apuntando a una dirección inválida (parche temporal no commiteado; el listado sigue funcionando). Verificar que se registran errores `descarga` con `codigo_bdns` y con el `ejecucion_id` impreso.
  2. Con la URL correcta, lanzar `python reprocesarErrores.py --dry-run` y luego `python reprocesarErrores.py --limite 3`. Verificar que los errores de esas convocatorias pasan a `resuelto` y que sus filas de `convocatorias` y `scoring_results` están actualizadas
- [x] 7.3 Contra la base de datos de desarrollo, el ciclo de un documento:
  1. Insertar un documento falso con una URL inválida en una convocatoria `Abierta` canónica.
  2. Lanzar `docker compose run --rm -e MAX_DOCS=5 ingesta` y verificar que hay un error `documento` pendiente con su `documento_id`.
  3. Lanzar `python reprocesarErrores.py --codigo <codigo_bdns>`. Como BDNS no lista ese documento, verificar que el documento se borra y su error pasa a `descartado`.
  4. Comprobar que no queda nada del documento falso


