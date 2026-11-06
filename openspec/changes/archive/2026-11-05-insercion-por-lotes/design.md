# Design

## Context

Ver `proposal.md` (Why) para las mediciones. Estado actual relevante:

- **Conexión.** `keywords/db.py` va en autocommit: cada sentencia se confirma sola. `Database` solo expone `query()`, sin inserción múltiple.
- **Bucle.** Las 5 tareas de carga iteran sobre los códigos y llaman a `datBBDD.consultar_convotaria(codigo, db, tipe, ejecucion)`, que hace todo para una convocatoria y devuelve `ok` / `no_canonica` / `no_existe` / `error`. `updateInfo.py` y `reprocesarErrores.py` usan ese resultado.
- **Órganos.** `buscar_organo_id()` hace un `SELECT` por convocatoria. Si el órgano no existe, hace `INSERT` + `SELECT`. **`organos` no tiene restricción única** sobre `(nivel1, nivel2, nivel3)` (hoy no hay duplicados).
- **Catálogos.** `buscar_o_insertar_catalogo()` hace lo mismo, pero `catalogo_items` sí tiene `UNIQUE (tipo, codigo)`.
- **Scoring.** `scorer.calcular_y_guardar()` lee la configuración activa y hace 3 sentencias:
  1. desmarca el `es_vigente` anterior;
  2. inserta el nuevo resultado;
  3. actualiza `convocatorias.score_pct`.

  El índice `idx_scoring_vigente` no es único.
- **Embedding.** `embedder.calcular_y_guardar()` codifica un texto y hace un `UPDATE`.
- **Cierre de errores.** `registro_errores.Ejecucion` cierra errores de una convocatoria por sentencia (`cerrar_pendientes(codigo, estado)` y `descartar_documentos_borrados(convocatoria_id)`).

## Goals / Non-Goals

**Goals:**
- Un único camino de código: procesar una convocatoria es procesar un lote de tamaño 1.
- Por lote, un número fijo de sentencias (≈ 8) en vez de ~22 por convocatoria.
- Cada fase de un lote es atómica (una sentencia), así que un fallo no deja una fase a medias para una parte del lote.

**Non-Goals:**
- Transacción por convocatoria o por lote completo: se mantiene el autocommit.
- Cambiar el contenido de lo que se guarda, el texto del embedding o el cálculo del scoring.
- Hacer configurable el tamaño de lote por variable de entorno.

## Decisions

### 1. Un solo camino: `procesar_convocatorias` y `consultar_convotaria` como lote de 1

Nuevas funciones en `keywords/datBBDD.py`:

```
procesar_convocatorias(codigos, db, tipe, ejecucion, *, pausa=0, dormir=time.sleep,
                       tam_lote=TAM_LOTE) -> dict[str, str]   # codigo -> resultado
procesar_lote(codigos, db, tipe, ejecucion, ...) -> dict[str, str]
consultar_convotaria(codigo, db, tipe, ejecucion) -> str      # = procesar_lote([codigo])[codigo]
```

- `procesar_convocatorias` quita los códigos repetidos (conservando el orden), parte en lotes de `TAM_LOTE = 50` y llama a `procesar_lote` para cada uno.
- La deduplicación es necesaria: si un mismo `id` aparece dos veces en un mismo `INSERT … ON CONFLICT DO UPDATE`, PostgreSQL lo rechaza ("cannot affect row a second time"), y el listado de BDNS puede repetir códigos entre páginas.
- `consultar_convotaria` conserva su firma y sus resultados, así que sus usos y los tests de un solo caso siguen valiendo.

*Alternativa descartada:* mantener `databaseInsert` por convocatoria y añadir aparte un camino por lotes. Serían dos implementaciones de la misma lógica (catálogos, fechas, cierre de errores) que acabarían divergiendo.

### 2. Fases de `procesar_lote`

| Fase | Sentencias | Si falla una convocatoria |
|---|---|---|
| 0. (solo `Recientes`) filtro: `SELECT codigo_bdns FROM convocatorias WHERE codigo_bdns = ANY(%s)` | 1 | — (las existentes dan `ok` sin más) |
| 1. Descarga: detalle de cada código, de uno en uno, con `pausa` entre peticiones; clasificación 200 / 204 / otro / excepción igual que hoy | 0 | `descarga` (registrada al momento) |
| 2. Preparación en Python: fechas, `organo_id` y catálogos (caché, decisión 3) y la tupla del UPSERT | 0, salvo órganos y catálogos nuevos | `upsert`, se aparta del lote |
| 3. UPSERT de convocatorias (`execute_values`) | 1 | `upsert` |
| 4. Documentos: un `DELETE` de los que BDNS ya no lista y un `INSERT … ON CONFLICT DO NOTHING` | 2 | `upsert` (como hoy: fallo de documentos = `upsert`, sin scoring ni embedding) |
| 5. Scoring: cálculo en Python por convocatoria y guardado en una sentencia (decisión 4) | 1 | `scoring` |
| 6. Embedding: `encode` de todos los textos del lote y un `UPDATE … FROM (VALUES …)` | 1 | `embedding` |
| 7. Cierre de errores (decisión 6) | ≤ 3 | — |

- Las convocatorias que fallan en la fase 3 o en la 4 no pasan a la 5 ni a la 6.
- Las que fallan en la 5 sí pasan a la 6.
- El resultado de cada convocatoria es `error` si falló alguna fase y `ok` si no, igual que hoy.

En un lote de 50 sin catálogos nuevos son **8 sentencias** (9 en `Recientes`), frente a ~1.100 hoy.

### 3. Caché por ejecución, a nivel de módulo en `datBBDD`

Un objeto `_Cache` perezoso en `datBBDD` (cada tarea es un proceso, así que el módulo vive lo que la ejecución, como el `_df_organos` actual). Al primer uso carga:
- `organos`: un dict `(nivel1, nivel2 or '', nivel3 or '')` → `[id, id_bdns_nivel3]`;
- `catalogo_items`: un dict `(tipo, codigo)` → `id`;
- la configuración activa de scoring, vía `scorer.cargar_config_activa(db)`.

Son 3 sentencias por ejecución. Para los tests hay una función `reiniciar_cache()`.

- **Órgano que no está en la caché:** se hace un `SELECT` y, si no está tampoco en la base de datos, un `INSERT … RETURNING id`. El `SELECT` previo mantiene la ventana de carrera con otra tarea igual que hoy; sin él, una tarea de horas usaría una foto vieja y podría duplicar órganos, que no tienen restricción única.
- **`id_bdns_nivel3` en NULL:** se reintenta una sola vez por órgano y ejecución (hoy se reintentaba en cada convocatoria, con el mismo resultado).
- **Catálogo que no está en la caché:** `INSERT … ON CONFLICT (tipo, codigo) DO NOTHING RETURNING id` y, si no devuelve fila (otro proceso lo creó), un `SELECT`. Aquí la restricción única sí existe.

*Alternativas descartadas:*
- Pasar la caché como parámetro desde cada tarea: añade plumbing en 5 tareas sin ganar nada, porque la ejecución ya es el proceso.
- Guardarla en `Ejecucion`: mezclaría la caché con el registro de errores.

### 4. Cada fase en una sola sentencia, para que sea atómica

Con autocommit, dos sentencias seguidas no son atómicas. Para que el scoring no quede a medias (vigente desmarcado sin resultado nuevo), la fase 5 es **una sentencia** con CTEs que modifican datos:

```sql
WITH v(cid, c1, …, c9, raw, pct, nivel, pesos, v9_estado) AS (VALUES %s),
     viejo AS (UPDATE scoring_results s SET es_vigente = FALSE
               FROM v WHERE s.convocatoria_id = v.cid AND s.es_vigente),
     nuevo AS (INSERT INTO scoring_results (…) SELECT … , TRUE FROM v)
UPDATE convocatorias c SET score_pct = v.pct, nivel_scoring = v.nivel, procesada = TRUE
FROM v WHERE c.id = v.cid
```

- Todas las CTEs ven la misma instantánea, así que el `UPDATE` de `viejo` no ve las filas que inserta `nuevo` y no las desmarca.
- El índice de vigentes no es único, así que no hay conflicto por el orden.

`execute_values` tiene que llamarse con `page_size = len(filas)` para que el lote vaya en **una** sentencia. Por defecto parte en páginas de 100, y eso rompería la atomicidad de un lote mayor.

Para las fases 3, 4 y 6 basta con una sentencia por fase. En la 4, el `DELETE` y el `INSERT` son dos sentencias, como hoy, y un corte entre ellas se corrige al re-guardar.

`Database` gana un método `ejecutar_lote(sql, filas, template=None)` que envuelve `psycopg2.extras.execute_values` (con `page_size=len(filas)`) y devuelve las filas si hay `RETURNING`.

### 5. Separar cálculo y guardado en `scorer` y `embedder`

- **`scorer`:**
  - `calcular_resultado(dat, pesos, umbrales)` es pura y offline: `calcular_score_completo` + `_historial_vacio`.
  - `guardar_lote(db, resultados)` hace la sentencia de la decisión 4.
  - `calcular_y_guardar(dat, db)` se queda como envoltorio (lote de 1) para quien lo use suelto, y sigue propagando excepciones.
- **`embedder`:**
  - `textos_para_lote(dats)` usa el `_texto_para_embedder` actual, sin cambios, para que siga coincidiendo con `scripts/backfill_embeddings.py`.
  - `calcular_lote(textos)` hace `encode(lista, normalize_embeddings=True)`. El vector de un texto en lote coincide con el calculado solo salvo redondeo (relleno y cálculo en lote cambian los últimos decimales). Por eso la spec pide similitud coseno ≥ 0,9999 y no igualdad exacta.
  - `guardar_lote(db, pares)` hace el `UPDATE`.

### 6. Fallback de una fase: lote → convocatoria a convocatoria

Hay un helper genérico `_fase(etapa, items, fn, ejecucion)`:
- intenta `fn(items)`;
- si lanza y hay más de un item, repite `fn([item])` para cada uno;
- si un item vuelve a fallar, se registra con su `etapa`, su `codigo_bdns` y su `convocatoria_id`, y se excluye de las fases siguientes que dependen de esta.

Un fallo de una sentencia de lote es raro (dato inesperado en una convocatoria), así que el coste del fallback, N sentencias, solo se paga en ese lote.

Para `upsert`, el `convocatoria_id` del error se obtiene como hoy (`_id_si_existe`), así que la FK no rechaza el registro.

*Alternativa descartada:* partir el lote por la mitad (bisección). Encuentra antes la convocatoria culpable con N grande, pero con 50 la diferencia no compensa la complejidad.

### 7. Cierre de errores por lote en `registro_errores`

- `cerrar_pendientes(codigos, estado)` acepta una lista (`e.codigo_bdns = ANY(%s)`).
- `descartar_documentos_borrados(convocatoria_ids=None)` acepta una lista.

Al final del lote:
1. `descartado` para los códigos `no_existe` / `no_canonica`;
2. `descartar_documentos_borrados` para las convocatorias cuya fase 4 terminó;
3. `resuelto` para las `ok`.

La semántica de cada cierre es la misma que hoy. Solo cambia que se aplica a varios códigos a la vez.

### 8. Tareas

| Tarea | Cambio |
|---|---|
| `convocatoriasFecha.py`, `convRecientes.py` | `procesar_convocatorias(codigos, db, tipe, ejecucion)` en vez del bucle |
| `convocatorias.py` | Igual, con `codigos[:1]` para conservar el `break` actual (pendiente de revisar aparte, fuera de alcance) |
| `updateInfo.py` | `procesar_convocatorias` con los códigos y, con el dict de resultados, cierra las `no_canonica` / `no_existe` como hoy |
| `reprocesarErrores.py` | `procesar_convocatorias(…, pausa=THROTTLE_SEGUNDOS, dormir=dormir)`; los contadores y la línea por convocatoria salen del dict de resultados |

## Risks / Trade-offs

- **[Riesgo] Una sentencia de lote mal construida falla siempre**, así que todo se hace por el fallback y se pierde la ganancia sin que se note. → Mitigación:
  - tests que cuentan sentencias y comprueban que el camino feliz no entra en el fallback;
  - el fallback imprime una línea por lote (`[lote] fase X: fallback a N convocatorias`) para que se vea en la consola.
- **[Riesgo] La caché vive toda la ejecución.** Si un administrador cambia la configuración de scoring a mitad de una carga, esa carga sigue con la anterior. → Es lo que fija la spec (un `pesos_snapshot` por ejecución). `pesos_snapshot` deja constancia de qué configuración se usó.
- **[Riesgo] Duplicar órganos con dos tareas a la vez.** → Mitigación: el `SELECT` previo antes de insertar deja la misma ventana que hoy. No se añade restricción única (sería un cambio de esquema; queda como mejora aparte).
- **[Trade-off] Un corte a mitad de lote** puede dejar convocatorias guardadas sin scoring o sin embedding nuevos. Es lo mismo que hoy con una convocatoria, pero ahora pueden ser hasta 50 a la vez. No se registra error porque el proceso murió. → La siguiente carga o el reproceso las vuelve a guardar completas. `scripts/backfill_embeddings.py` cubre los embeddings que falten.
- **[Trade-off] Embedding en lote en CPU:** solo ~12 % más rápido. La ganancia real del cambio está en la base de datos; el lote del embedding sale casi gratis y prepara el camino para GPU.
- **[Trade-off] Memoria:** 50 detalles de BDNS y 50 vectores de 1024 floats ocupan pocos MB.

## Migration Plan

1. Sin migración de esquema.
2. Desplegar el código. La primera carga diaria (`convRecientes.py`) ya usa lotes.
3. Verificación en desarrollo:
   - lanzar `convocatoriasFecha.py` para un día y anotar el tiempo total y el número de convocatorias;
   - comprobar que no hay errores nuevos en `errores_procesamiento` para esa ejecución;
   - para una muestra de esas convocatorias, comparar su scoring y su embedding con los de procesarlas solas (`reprocesarErrores.py --codigo`).
4. **Marcha atrás:** revertir el commit. No hay datos que deshacer, porque el formato de lo que se guarda no cambia.
