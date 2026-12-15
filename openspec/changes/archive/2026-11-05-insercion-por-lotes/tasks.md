# Tasks

## 1. Base: inserción múltiple y cierres por lote

- [x] 1.1 `keywords/db.py`: añadir `Database.ejecutar_lote(sql, filas, template=None)` sobre `psycopg2.extras.execute_values` con `page_size=len(filas)` (una sola sentencia), que devuelve las filas si hay `RETURNING` y `None` si no. Verificar con un test en `tests/test_db.py` con conexión simulada: 120 filas generan **una** llamada a `execute`, y una lista vacía no ejecuta nada
- [x] 1.2 `keywords/registro_errores.py`:
  - `cerrar_pendientes(codigos, estado)` acepta una lista (`codigo_bdns = ANY(%s)`);
  - `descartar_documentos_borrados(convocatoria_ids=None)` acepta una lista (sin argumento, sigue cerrando para todas).

  Actualizar los usos actuales (`datBBDD`, `reprocesarErrores`). Verificar con `tests/test_registro_errores.py`: los parámetros llegan como lista, una lista vacía no lanza sentencia, y la semántica de `resuelto` / `descartado` por etapa no cambia

## 2. Caché por ejecución de órganos, catálogos y configuración

- [x] 2.1 `keywords/datBBDD.py`: `_Cache` perezosa a nivel de módulo, con `reiniciar_cache()`.
  - Carga en 3 sentencias `organos`, `catalogo_items` y la configuración activa (`scorer.cargar_config_activa`).
  - `buscar_organo_id` y `buscar_o_insertar_catalogo` leen de ella.
  - Órgano que falta: `SELECT` y, si tampoco está en la base de datos, `INSERT … RETURNING id`.
  - Catálogo que falta: `INSERT … ON CONFLICT (tipo, codigo) DO NOTHING RETURNING id` y `SELECT` si no devuelve fila.
  - `id_bdns_nivel3` en NULL se reintenta una sola vez por órgano y ejecución.

  Verificar con tests de base de datos falsa (`tests/test_datbbdd_cache.py`):
  - 10 convocatorias del mismo órgano nuevo → un solo `INSERT INTO organos` y el mismo `organo_id`;
  - con órganos y catálogos ya cargados → 0 consultas al resolverlos;
  - un `INSERT` de catálogo sin fila devuelta → `SELECT` de respaldo
- [x] 2.2 Documentar la caché en `ARQUITECTURA.md` (componentes y "Trampas conocidas": `reiniciar_cache()` en tests y configuración de scoring fija por ejecución) y en `CLAUDE.md` (mapa del código). Verificar que no queda texto que diga que `buscar_organo_id` consulta la base de datos en cada convocatoria

## 3. Scoring y embedding: separar cálculo y guardado

- [x] 3.1 `keywords/scorer.py`:
  - `calcular_resultado(dat, pesos, umbrales)` es pura y sin red;
  - `guardar_lote(db, resultados)` es una sola sentencia con CTEs: desmarca vigente, inserta y actualiza `convocatorias`;
  - `calcular_y_guardar(dat, db)` queda como lote de 1 y sigue propagando excepciones.

  Verificar con tests: `guardar_lote` de 3 resultados = 1 llamada a `ejecutar_lote`; `calcular_resultado` da el mismo resultado que el `calcular_y_guardar` actual para los casos de `tests/` existentes; el módulo sigue sin importar `requests`
- [x] 3.2 Comprobar `scorer.guardar_lote` contra un PostgreSQL desechable en docker (`pgvector/pgvector:pg15` + `schema_init.sql`): tras guardar dos veces el lote de las mismas 3 convocatorias, hay exactamente 1 fila `es_vigente = TRUE` por convocatoria, y `convocatorias.score_pct` coincide con ella. Borrar el contenedor al terminar
- [x] 3.3 `keywords/embedder.py`: `textos_para_lote(dats)` (usa `_texto_para_embedder` sin cambios), `calcular_lote(textos)` con `encode` en lista, `guardar_lote(db, pares)` con un `UPDATE … FROM (VALUES …)` y `calcular_y_guardar` como lote de 1. Las convocatorias sin texto se saltan como hoy. Verificar con un test con modelo simulado (una llamada a `encode` y una a `ejecutar_lote` para 5 convocatorias) y, a mano con el modelo real, similitud coseno ≥ 0,9999 entre el vector de un texto en un lote de 32 y el calculado solo

## 4. Procesamiento por lotes en `datBBDD`

- [x] 4.1 Helper `_fase(etapa, items, fn, ejecucion)`: intenta el lote; si lanza, repite item a item; registra los que vuelven a fallar con su etapa, `codigo_bdns` y `convocatoria_id` (`_id_si_existe` para `upsert`); imprime una línea `[lote] fase X: fallback a N convocatorias`. Devuelve los items que pasaron. Verificar con tests unitarios del helper: lote correcto (1 llamada), un item malo en 5 (6 llamadas, 1 registro, 4 devueltos) y lote de 1 que falla (1 registro, sin reintento)
- [x] 4.2 `procesar_lote(codigos, db, tipe, ejecucion, *, pausa, dormir)` con las fases 0–7 del design:
  - filtro previo solo en `Recientes`;
  - descarga de uno en uno con `pausa` entre peticiones, la misma clasificación y los mismos 5 intentos con `timeout=60`;
  - preparación en Python con los fallos registrados como `upsert`;
  - UPSERT y documentos con `ejecutar_lote`, sin scoring ni embedding para las que fallen;
  - scoring y embedding por `_fase`;
  - cierre de errores por lote.

  `procesar_convocatorias` deduplica códigos conservando el orden y parte en lotes de `TAM_LOTE = 50`. `consultar_convotaria` pasa a ser `procesar_lote([codigo])[codigo]` y `databaseInsert` desaparece. Verificar con `tests/test_datbbdd_lotes.py` (BDNS y base de datos simuladas):
  - 120 códigos → 3 lotes;
  - número de sentencias de un lote de 50 = el de un lote de 5 (sin catálogos nuevos);
  - el UPSERT falla solo con el id 10 → 49 guardadas y 1 error `upsert`;
  - falla el scoring de una → registrada, con embedding;
  - falla el embedding de una → solo esa registrada;
  - 2 respuestas 500 → 2 errores `descarga` y 48 guardadas;
  - `Recientes` con 90 de 100 existentes → 10 peticiones a BDNS;
  - códigos repetidos → una sola petición;
  - `pausa` → `dormir` entre peticiones y nunca antes de la primera
- [x] 4.3 Adaptar `tests/test_datbbdd_errores.py` al nuevo camino (`consultar_convotaria` como lote de 1) sin perder ningún caso existente. Verificar que pasan con los mismos resultados esperados (`ok` / `no_canonica` / `no_existe` / `error`) y los mismos registros y cierres

## 5. Tareas de carga

- [x] 5.1 `convocatoriasFecha.py`, `convRecientes.py` y `convocatorias.py` (este con `codigos[:1]` para conservar el `break`): usar `procesar_convocatorias`. Verificar con `tests/test_tareas_carga.py`: se llama una vez con la lista del listado y el resumen sale aunque la llamada lance
- [x] 5.2 `updateInfo.py`: `procesar_convocatorias` con los códigos de las filas; cerrar solo las `no_canonica` / `no_existe` usando el dict de resultados; registrar `cierre` si falla `update_date`. Verificar con `tests/test_update_info.py`: los mismos casos actuales (`error` no cierra, `no_existe` sí, fallo de `update_date` registrado)
- [x] 5.3 `reprocesarErrores.py`: `procesar_convocatorias(…, pausa=THROTTLE_SEGUNDOS, dormir=dormir)`; contadores y línea `[i/n] codigo: resultado` desde el dict. Verificar con `tests/test_reprocesar_errores.py`: contadores iguales a los de hoy, `--dry-run` sin peticiones y 0,5 s entre peticiones
- [x] 5.4 Documentar en `README.md` (sección de tareas y de errores: procesamiento por lotes de 50, `convRecientes` solo pide las nuevas) y en `ARQUITECTURA.md` (diagrama de secuencia de la ingesta por fases, tabla de sentencias por lote, fallback y límite de "Sin transacción por convocatoria" actualizado a lote). Verificar que los diagramas y tablas mencionan `procesar_convocatorias` y ya no `databaseInsert`

## 6. Verificación de integración

- [x] 6.1 Ejecutar `python -m unittest discover -s tests` y verificar que pasan todos, nuevos y existentes
- [x] 6.2 Contra la base de datos de desarrollo, con aprobación del usuario: lanzar `convocatoriasFecha.py` para un día con convocatorias y anotar el tiempo total y por convocatoria. Verificar que la ejecución no registra errores nuevos en `errores_procesamiento` y que el tiempo por convocatoria baja de ~5,5 s a la parte de BDNS y embedding (≈ 1,6 s en CPU)
- [x] 6.3 Para 3 convocatorias de esa carga, lanzar `python reprocesarErrores.py --codigo <c>` (lote de 1) y verificar que su fila de `convocatorias`, sus documentos y su `scoring_results` vigente son iguales a los del lote, y su embedding tiene similitud coseno ≥ 0,9999
