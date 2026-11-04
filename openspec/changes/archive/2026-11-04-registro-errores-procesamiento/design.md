# Design

## Context

- **Conexión.** `keywords/db.py` trabaja en autocommit. Un INSERT de error es independiente del UPSERT que falló y no lo deshace. Una sentencia fallida no deja la conexión abortada para la siguiente.
- **Flujo de ingesta.** Las tareas llaman a `traer_convocatorias(params)` (listado paginado) y, por cada código, a `datBBDD.consultar_convotaria(codigo, db, tipe)`. Esta hace hasta 5 peticiones a `/convocatorias?numConv=` y llama a `databaseInsert(dat, db, tipe)`, que ejecuta en orden:
  1. órgano y catálogos (puede tocar BDNS la primera vez que ve un órgano);
  2. UPSERT;
  3. documentos;
  4. `scorer.calcular_y_guardar`;
  5. `embedder.calcular_y_guardar`.
- **Modo `Recientes`.** `databaseInsert` sale sin hacer nada si la convocatoria ya existe. Por eso no sirve para reprocesar.
- **Peticiones sin `timeout`.** Ni el listado ni la descarga ponen `timeout` en `requests.get`: un BDNS colgado bloquea la tarea sin llegar a producir un error.
- **Reintento propio de V9.** `resolverHistorial.py` ya reintenta con `v9_estado` y `v9_intentos` (tope 5) y throttling de 0,5 s.
- **Ingesta de documentos.** `ingest_documentos.py` está en la raíz de este repo (traído de oceano-data sin cambios de comportamiento). Corre en docker con GPU: `docker/Dockerfile.ingesta`, servicio `ingesta` de `docker-compose.yml`, con PyMuPDF, OCR y torch con CUDA, que no entran en el `.venv` del robot. Hoy funciona así:
  - Selecciona los documentos de convocatorias `Abierta` canónicas que no tienen chunks, con un `LIMIT MAX_DOCS`.
  - Su conexión **no** es autocommit: hace commit por documento y rollback si falla.
  - Si falla la descarga o la extracción, o no saca texto, solo lo imprime. El documento sigue sin chunks y se reintenta en cada ejecución.
  - Se conecta con `OCEANO_DSN`, que `docker-compose.yml` construye con las `DB_*` del `.env`.
- **`_update_documentos`** (dentro de `databaseInsert`) borra los documentos que BDNS ya no lista, y sus chunks caen en cascada. Lo hace en cada re-guardado (`Todas`, `Fechas`, `UPDATE`), nunca en `Recientes` con la convocatoria ya existente, y tampoco cuando la API devuelve una lista vacía (`if not docs: return`).
- **`convocatorias.py` tiene un `break`** que procesa solo la primera convocatoria. Este cambio no lo toca: se señala para revisarlo aparte.
- **Tests.** Simulan la base de datos con objetos falsos con `query(sql, data)` (`tests/test_estandarizacion.py`) o con `MagicMock` (`tests/test_db.py`).

## Goals / Non-Goals

**Goals:**
- Un único punto que escribe en `errores_procesamiento`, que nunca lanza excepciones.
- La clasificación de errores por etapa vive en `datBBDD`, que es quien orquesta las etapas. `scorer.py` y `embedder.py` no conocen el registro.
- Reprocesar reutiliza exactamente el mismo camino que la carga (`consultar_convotaria`). No es una copia.
- Ningún documento se reintenta sin fin, y el de un documento que BDNS ya no lista se descarta solo.

**Non-Goals:**
- Una tabla de ejecuciones, métricas o alertas.
- Reintentos automáticos de respuestas 5xx dentro de la misma ejecución: los cubre el reproceso.
- Comprobar las URLs de los documentos desde el reproceso (HEAD/GET): la descarga la reintenta la ingesta.
- Registrar errores de la estandarización con LLM.
- Paralelizar el reproceso.

## Decisions

1. **Una fila por ocurrencia, sin deduplicar.**
   - La historia completa es la trazabilidad pedida.
   - El reproceso agrupa por `codigo_bdns` al seleccionar, así que las filas repetidas no cuestan reprocesos.
   - El tope de intentos se cuenta con las filas pendientes de `tarea = 'reprocesarErrores'`, sin un contador aparte que mantener.
   - *Alternativa:* una fila por (convocatoria, etapa) con contador de ocurrencias. Descartada: pierde el mensaje y la traza de cada intento, y obliga a hacer UPSERT con condiciones.

2. **Esquema de `errores_procesamiento`** (migración `010`):

   | Columna | Tipo |
   |---|---|
   | `id` | `BIGSERIAL PRIMARY KEY` |
   | `created_at` | `TIMESTAMPTZ NOT NULL DEFAULT NOW()` |
   | `ejecucion_id` | `UUID NOT NULL` |
   | `tarea` | `TEXT NOT NULL` |
   | `etapa` | `TEXT NOT NULL` con `CHECK` sobre las 8 etapas |
   | `codigo_bdns` | `TEXT` |
   | `convocatoria_id` | `BIGINT REFERENCES convocatorias(id) ON DELETE SET NULL` |
   | `documento_id` | `INTEGER`, **sin FK** |
   | `tipo_error` | `TEXT NOT NULL` |
   | `http_status` | `INTEGER` |
   | `mensaje` | `TEXT NOT NULL` |
   | `traza` | `TEXT` |
   | `contexto` | `JSONB NOT NULL DEFAULT '{}'` |
   | `estado` | `TEXT NOT NULL DEFAULT 'pendiente'` con `CHECK` (`pendiente`, `resuelto`, `descartado`) |
   | `cerrado_at` | `TIMESTAMPTZ` |
   | `cerrado_por_ejecucion` | `UUID` |

   Índices:
   - parcial `(codigo_bdns, created_at) WHERE estado = 'pendiente'`, para la selección del reproceso y el cierre;
   - parcial `(documento_id) WHERE etapa = 'documento' AND estado = 'pendiente'`, para que la ingesta excluya documentos y para cerrar sus errores;
   - `(ejecucion_id)`;
   - `(etapa, created_at)`.

   Detalles:
   - El `ejecucion_id` se genera en Python con `uuid.uuid4()`, sin depender de `uuid-ossp`.
   - La FK con `SET NULL` conserva el error aunque se borre la convocatoria. Admite NULL para las descargas que fallan antes de existir la fila.
   - *Alternativa:* sin FK. Descartada: la FK impide ids inventados y no estorba.
   - `documento_id` no tiene FK a propósito. Cuando `_update_documentos` borra un documento, sus errores tienen que seguir diciendo qué documento era, para poder pasarlos a `descartado`. Con `ON DELETE SET NULL` se perdería, y con `CASCADE` desaparecería la traza.

3. **`keywords/registro_errores.py` con una clase `Ejecucion(db, tarea)`.** Cada tarea crea una al empezar y la pasa hacia abajo. La clase tiene:
   - `id`;
   - `errores` (contador);
   - `registrar(etapa, error, *, codigo_bdns=None, convocatoria_id=None, documento_id=None, http_status=None, tipo_error=None, contexto=None)`, que acepta una excepción o un texto. Con una excepción saca `tipo_error` de su clase y la traza de `traceback.format_exception`; con un texto, `tipo_error` es obligatorio. Trunca a 8.000 caracteres. Todo va dentro de `try/except`: si falla, escribe ambos errores en `stderr`;
   - `cerrar_pendientes(codigo_bdns, estado)`, para las etapas reprocesables (decisión 14);
   - `cerrar_documento(documento_id)`, que pasa a `resuelto` los pendientes de `documento` de ese documento;
   - `descartar_documentos_borrados(convocatoria_id=None)`, que pasa a `descartado` los pendientes de `documento` cuyo `documento_id` ya no está en `documentos`. Sin argumento, lo hace para todos;
   - `cerrar_historial(convocatoria_id)`, para `historial_v9`;
   - `resumen()`, que devuelve la línea "ejecución <id>: N errores registrados".

   *Alternativa:* una variable global con la ejecución actual. Descartada: dependencia implícita entre módulos, y los tests tendrían que reiniciarla.

4. **`consultar_convotaria(codigo, db, tipe, ejecucion)` devuelve `'ok' | 'no_canonica' | 'no_existe' | 'error'`.**
   - Mantiene los 5 intentos ante excepción de red y añade `timeout=60` a la petición.
   - Con cualquier otro estado HTTP, o tras agotar los intentos, registra `descarga` (con `http_status` si lo hay) y devuelve `error`.
   - Envuelve `databaseInsert` en `try/except`: una excepción ahí se registra como `upsert` y devuelve `error`.
   - Con `no_canonica` / `no_existe`, cierra los pendientes como `descartado`.
   - Tras un `databaseInsert` que llega a `_update_documentos` (resultado `True` o `False`), llama a `descartar_documentos_borrados(convocatoria_id)`: los documentos que BDNS ya no lista se acaban de borrar.
   - El nuevo parámetro `ejecucion` es obligatorio. Solo hay 4 llamadores y todos se actualizan en este cambio.

5. **`databaseInsert` aísla scoring y embedding.**
   - `scorer.calcular_y_guardar` y `embedder.calcular_y_guardar` pierden su `try/except` con `print` y propagan la excepción.
   - `databaseInsert` llama a cada uno dentro de su propio `try/except`, registra `scoring` o `embedding` y sigue: el embedding se intenta aunque falle el scoring.
   - Devuelve `True` si todo fue bien, `False` si falló alguna de las dos etapas y `None` si se omitió (`Recientes` con la convocatoria ya existente).
   - `consultar_convotaria` traduce: `True` → `ok` y cierra pendientes como `resuelto`; `False` → `error`; `None` → `ok` sin cerrar nada, porque no se procesó.
   - Todo lo anterior al UPSERT (fechas, órgano, catálogos), el propio UPSERT y los documentos cuentan como etapa `upsert`.
   - *Alternativa:* que scorer y embedder registren ellos mismos. Descartada: repartiría el registro en tres módulos, y `scorer` tiene que seguir sin saber nada de la ingesta.

6. **`traer_convocatorias(params, ejecucion)`.**
   - Inicializa la lista antes de la primera petición.
   - Si la primera falla, registra `listado` y devuelve `[]`.
   - Si falla una página, registra `listado` con `{"params": ..., "pagina": n}` y sigue con las demás.
   - `timeout=60` en todas las peticiones.

7. **`updateInfo.py` y `updateConvoca.py`.**
   - `updateInfo` cierra solo con `no_canonica` / `no_existe`.
   - El `update_date` de ambas tareas va dentro de un `try/except` por fila que registra `cierre` con `convocatoria_id`.
   - Si falla la consulta inicial de convocatorias a revisar, se registra `cierre` sin convocatoria y la tarea termina.

8. **`resolverHistorial.py`.**
   - `_marcar_error` también registra `historial_v9` con `convocatoria_id`, la clase `HistorialBDNSError` y su mensaje.
   - Cuando la fila se resuelve, llama a `cerrar_historial(convocatoria_id)`.
   - Sus filas `sin_organo` no son errores: es un dato que falta, no un fallo, y no se registran.

9. **`reprocesarErrores.py` en la raíz**, como las demás tareas.
   - Lo primero, sin llamar a BDNS: `descartar_documentos_borrados()` para todos, y pasar a `resuelto` los pendientes de `documento` cuyo documento ya tiene chunks. Esto último cubre que la ingesta guarde los chunks y falle justo al cerrar el error.
   - Selección en una consulta: `GROUP BY codigo_bdns` sobre los pendientes de etapas reprocesables, con `HAVING count(*) FILTER (WHERE tarea = 'reprocesarErrores') < max_intentos`, ordenada por `min(created_at)` y con `LIMIT`. Los omitidos por tope se cuentan con la misma consulta y la condición invertida.
   - Se suman (con `UNION`, sin repetir `codigo_bdns`) las convocatorias con pendientes de `documento` en documentos que no han llegado a `MAX_INTENTOS_DOCUMENTO`. El objetivo es solo volver a pedir la convocatoria, para que `_update_documentos` borre el documento si BDNS ya no lo lista.
   - Esos errores de `documento` **no** se resuelven con un `ok`: si el documento sigue en la API, se quedan `pendiente` para la ingesta. El resumen cuenta los descartados, los que siguen pendientes y los agotados (con `MAX_INTENTOS_DOCUMENTO` o más pendientes), y lista estos últimos con su url y su último error para revisarlos a mano.
   - Llama a `consultar_convotaria(codigo, db, 'Reproceso', ejecucion)`. El modo `Reproceso` no es `Recientes`, así que hace UPSERT aunque la convocatoria exista.
   - Espera 0,5 s entre convocatorias, como `resolverHistorial.py`, para no castigar a BDNS.
   - `--dry-run` solo ejecuta las consultas de selección.
   - Los errores de `listado` pendientes se imprimen con su `contexto` (fechas de los parámetros) para relanzar `convocatoriasFecha.py`.

10. **Cada tarea crea su `Ejecucion`** con su nombre de módulo, la pasa hacia abajo e imprime `ejecucion.resumen()` en un `finally`, para que también salga si la tarea aborta.

11. **Etapa `documento`.** Las 8 etapas se agrupan así:
    - reprocesables por convocatoria: `descarga`, `upsert`, `scoring`, `embedding`;
    - `documento`;
    - no reprocesables: `listado`, `cierre`, `historial_v9`.

    `documento` es un fallo del PDF, no de la convocatoria, así que re-guardar la convocatoria no lo arregla. Por eso tiene su propio ciclo: lo cierra la ingesta o el borrado del documento.

12. **La ingesta usa el registro y la conexión del robot.** `ingest_documentos.py` crea una `Ejecucion(db, 'ingest_documentos')` con `keywords/registro_errores.py`, igual que las demás tareas.
    - Abre dos conexiones con `keywords/db.py`:
      - `conectar()` (autocommit) para el registro, porque el INSERT del error no puede depender del rollback del documento;
      - una nueva `conectar_transaccional()`, con las mismas `DB_*` y autocommit apagado, para los chunks, que necesitan commit o rollback por documento.
    - `db.py` añade `sslmode` si existe `DB_SSLMODE`. Sin esa variable se comporta como hoy.
    - Desaparece `OCEANO_DSN`: `docker-compose.yml` pasa las `DB_*` del `.env`.
    - La imagen copia `keywords/db.py` y `keywords/registro_errores.py`, que se añaden a la lista blanca de `.dockerignore`. `python-dotenv` ya está en `requirements-ingesta.txt`.
    - *Alternativa:* un escritor propio dentro de la ingesta. Descartada ahora que la ingesta vive en este repo: duplicaría el contrato de columnas y la regla de "registrar nunca interrumpe".

13. **Cambios en `procesar()` de la ingesta:**
    - La consulta añade `c.codigo_bdns` y excluye los documentos que tengan:
      - `MAX_INTENTOS_DOCUMENTO` o más errores `documento` pendientes;
      - o algún error `documento` `descartado`.
      Así un documento que siempre falla deja de ocupar huecos de `MAX_DOCS`.
    - Excepción al descargar o extraer: rollback y `registrar('documento', e, codigo_bdns=…, convocatoria_id=…, documento_id=…, http_status=…, contexto={'url': …, 'nombre': …})`. `http_status` sale de `e.response.status_code` si es un `requests.HTTPError`.
    - Sin texto extraíble: `registrar('documento', 'sin texto extraíble (¿escaneado sin OCR?)', tipo_error='SinTextoExtraible', …)`. Cuenta para el tope como cualquier otro fallo.
    - Éxito: después del commit de los chunks, `cerrar_documento(documento_id)`.
    - `print(ejecucion.resumen())` en un `finally` de `main()`.
    - `MAX_INTENTOS_DOCUMENTO = 3` es una constante de `registro_errores.py`. La comparten la ingesta y el reproceso, así no hay dos topes que mantener iguales.

14. **Cierre de errores según el resultado de `consultar_convotaria`.**

    | Resultado | Etapas reprocesables | `documento` |
    |---|---|---|
    | `ok` | `resuelto` | Solo los de documentos borrados pasan a `descartado` (decisión 4) |
    | `no_canonica`, `no_existe` | `descartado` | Todos los de la convocatoria pasan a `descartado`: ya no hay nada que procesar |
    | `error` por scoring o embedding (el UPSERT y los documentos ya se guardaron) | siguen `pendiente` | Solo los de documentos borrados pasan a `descartado` |
    | `error` en la descarga o el UPSERT | siguen `pendiente` | Sin cambios |

15. **`_update_documentos` con lista vacía.**
    - Si la API devuelve la convocatoria sin documentos, borra todos los suyos (`DELETE … WHERE convocatoria_id = %s`) en vez de salir sin hacer nada.
    - Solo se aplica cuando el detalle de BDNS trae `documentos` vacío o ausente en una respuesta 200 canónica, que es el único camino que llega a `databaseInsert`.
    - *Alternativa:* no tocar el hueco. Descartada: en ese caso el documento desaparecido nunca se borraría y su error quedaría pendiente para siempre.

## Risks / Trade-offs

- [Si BDNS se cae en medio de una carga diaria se registran miles de filas `descarga`] → Es lo que tiene que pasar para poder reprocesar. El reproceso agrupa por convocatoria y tiene `--limite`. Más adelante se podría añadir una purga, pero hoy no se pide.
- [Quitar el `try/except` de `scorer`/`embedder` cambia su contrato: una llamada nueva que no capture podría cortar la ingesta] → Solo los llama `databaseInsert`. Se actualizan sus docstrings, y un test cubre que un fallo de scoring deja el UPSERT y sigue con el embedding.
- [El `timeout` de 60 s puede cortar una respuesta lenta pero válida] → Se convierte en un error `descarga` reprocesable, en vez de un bloqueo indefinido.
- [La traza puede incluir valores de la convocatoria] → Es información pública de BDNS. `contexto` nunca incluye la conexión. psycopg2 no pone la contraseña en sus mensajes, pero tampoco se registran objetos de conexión.
- [Varias tareas a la vez, por ejemplo una carga y el reproceso, cierran los mismos errores] → El cierre es un `UPDATE ... WHERE estado = 'pendiente'`: idempotente y sin conflicto.
- [Una convocatoria que deja de ser canónica en BDNS se descarta y desaparece del reproceso] → Es correcto: la ingesta no la guardaría tampoco.
- [La ingesta consulta `errores_procesamiento` al seleccionar: sin la migración aplicada falla entera, no solo el registro] → Orden de despliegue: migración primero (ver Migration Plan).
- [Si BDNS devuelve un día por error una convocatoria sin documentos, se borran sus documentos y chunks] → Se recrean en cuanto BDNS vuelva a listarlos, con el coste de GPU de volver a trocearlos. Además, la ficha estandarizada cambia de hash y se re-estandariza (coste de LLM). Es el mismo riesgo que ya existe hoy cuando la lista viene incompleta.
- [Un documento caído temporalmente agota sus 3 intentos en 3 días y deja de intentarse] → Queda `pendiente` y listado en el resumen del reproceso. Para volver a intentarlo se pasan a mano sus pendientes a `resuelto` con `cerrado_por_ejecucion` NULL (cierre manual). La consulta se documenta en el README. No se borran filas: se conserva la traza.
- [El reproceso de una convocatoria solo por un error de `documento` recalcula su scoring y embedding] → Coste de CPU de una convocatoria; acotado por `--limite`.

## Migration Plan

1. Con aprobación del usuario: `pg_dump -U postgres oceano_azul > backup.sql`.
2. `psql -U postgres -d oceano_azul -f migrations/010_errores_procesamiento.sql`. Es re-ejecutable (`IF NOT EXISTS`) y termina con un `DO $$` de verificación.
3. Desplegar el código y reconstruir la imagen: `docker compose build ingesta`.
   - Si las tareas del `.venv` corren sin la tabla, cada `registrar` falla y lo escribe en `stderr`, pero la carga sigue funcionando.
   - `ingest_documentos.py`, en cambio, consulta la tabla al seleccionar y sin ella no procesa nada.
   - Por eso el orden obligatorio es migración primero y código después.
4. Vuelta atrás: revertir el código, reconstruir la imagen y `DROP TABLE errores_procesamiento;`. Ninguna otra tabla depende de ella.
