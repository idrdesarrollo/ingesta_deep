# Arquitectura — Océano Azul / Robot de convocatorias BDNS

> Documento de arquitectura del repositorio `obtencion_convocatorias`.
> Refleja el código en `main` a fecha 2026-09-22 (commit `63b12f6`).

---

## 1. Propósito y alcance

Robot de extracción diaria de la **BDNS** (Base de Datos Nacional de
Subvenciones) que mantiene un catálogo local de convocatorias públicas
españolas, puntuado y vectorizado.

**Alcance de este repositorio — nivel convocatoria:**

| Incluido | Excluido (a propósito) |
|---|---|
| Ingesta desde la API BDNS | Recuperación híbrida y reranking |
| UPSERT en PostgreSQL | LLM en la ingesta diaria |
| Scoring V1–V9 por reglas (offline) | API HTTP / frontend |
| Embedding BGE-M3 de la convocatoria | Dependencias de PDF u OCR en el `.venv` del robot |
| Resolución diferida del historial V9 | |
| Estandarización manual con LLM (`estandarizarConvocatorias.py`) | |
| Ingesta de documentos → `documento_chunks` (`ingest_documentos.py`, solo en docker con GPU) | |

Lo excluido pertenece a otro proyecto. La ingesta de documentos vive en este
repo pero **fuera del `.venv`**: corre en docker (`docker/Dockerfile.ingesta`,
servicio `ingesta` de `docker-compose.yml`), así que PyMuPDF, OCR y torch con
CUDA no entran en el robot. Ninguna tarea del `.venv` la importa.

La estandarización es una tarea
**manual y separada de la ingesta**: **lee** `documento_chunks` (lo genera
`ingest_documentos.py`), llama a un LLM y escribe solo en
`convocatoria_estandarizacion` (migración 009). Ninguna tarea de ingesta ni
`datBBDD.procesar_convocatorias()` importa sus módulos. **La restricción arquitectónica
principal es que este robot siga siendo ligero y rápido**: sin GPU, sin colas,
sin microservicios, y con la ruta caliente de ingesta libre de latencia de red
ajena a la propia descarga.

---

## 2. Vista de contexto

```mermaid
graph LR
    subgraph EXT["Sistemas externos"]
        BDNS["API BDNS<br/>infosubvenciones.es/bdnstrans/api<br/>/convocatorias · /busqueda · /organos"]
        HF["Hugging Face Hub<br/>BAAI/bge-m3<br/>(descarga inicial del modelo)"]
    end

    subgraph RC["Programador de tareas de Windows"]
        SCHED["Scheduler<br/>(horario propio por tarea)"]
    end

    ROBOT["<b>Robot obtencion_convocatorias</b><br/>6 tareas · Python 3.13 · venv"]

    PG[("PostgreSQL 15+<br/>pgvector · uuid-ossp<br/>BD oceano_azul")]

    CONSUM["Consumidores aguas abajo<br/>(dashboard, RAG, alertas)<br/><i>fuera de este repo</i>"]

    SCHED --> ROBOT
    WI <--> ROBOT
    ROBOT -->|"HTTPS GET"| BDNS
    ROBOT -->|"carga modelo 1ª vez"| HF
    ROBOT -->|"UPSERT / UPDATE"| PG
    PG --> CONSUM

    style ROBOT fill:#1D9E75,color:#fff
    style PG fill:#378ADD,color:#fff
```

**Credenciales:** variables de entorno (`DB_HOST`, `DB_NAME`, `DB_USER`,
`DB_PASSWORD`, `DB_PORT`), cargadas desde `.env` (ignorado por git; plantilla
en `.env.example`). Nunca en el código ni en git.

---

## 3. Vista de componentes

```mermaid
graph TD
    subgraph TASKS["Tareas (scripts Python)"]
        T1["convocatorias.py<br/><i>Traer todas</i>"]
        T2["convRecientes.py<br/><i>Traer recientes (D-1)</i>"]
        T3["convocatoriasFecha.py<br/><i>Traer por fecha</i>"]
        T4["updateConvoca.py<br/><i>Actualizar vigencia</i>"]
        T5["updateInfo.py<br/><i>Refrescar abiertas</i>"]
        T6["resolverHistorial.py<br/><i>Resolver V9</i>"]
        T7["reprocesarErrores.py<br/><i>Reprocesar errores</i>"]
    end

    subgraph KW["keywords/ — lógica reutilizable"]
        LC["listar_convocatorias.py<br/>cliente API · paginación"]
        DB["<b>datBBDD.py</b><br/>UPSERT · catálogos · orquestación"]
        GO["get_organo.py<br/>catálogo /organos → DataFrame"]
        RF["resolucion_fechas.py<br/>fechas en texto libre es/ca/gl<br/><i>sin BD</i>"]
        SC["<b>scorer.py</b><br/>V1–V8 reglas + keywords<br/><i>100% offline: no importa requests</i>"]
        HI["historial.py<br/>V9 contra BDNS<br/><i>única parte con red del scoring</i>"]
        EM["embedder.py<br/>BGE-M3 1024d · singleton perezoso"]
        RE["registro_errores.py<br/>errores_procesamiento<br/><i>único escritor · nunca lanza</i>"]
    end

    VARS["variables/variables_.py<br/>catálogos y mapeos"]

    subgraph SCRIPTS["scripts/ — fuera del entorno del robot"]
        BE["backfill_embeddings.py<br/><i>necesita torch + CUDA</i>"]
        BO["backfill_id_bdns_nivel3.py<br/><i>psycopg2 directo · idempotente</i>"]
    end

    PG[("PostgreSQL")]
    BDNS["API BDNS"]

    T1 --> LC
    T2 --> LC
    T3 --> LC
    T1 --> DB
    T2 --> DB
    T3 --> DB
    T4 --> DB
    T5 --> DB
    T6 --> DB
    T6 --> SC
    T6 --> HI
    T7 --> DB
    T7 --> RE
    DB --> RE
    LC --> RE
    T6 --> RE
    RE --> PG

    LC --> BDNS
    GO --> BDNS
    HI --> BDNS

    DB --> GO
    DB --> RF
    DB --> SC
    DB --> EM
    DB --> VARS
    SC --> VARS

    DB --> PG
    SC --> PG
    EM --> PG
    BE --> PG
    BO --> PG

    style DB fill:#1D9E75,color:#fff
    style SC fill:#1D9E75,color:#fff
    style HI fill:#EF9F27,color:#fff
```

### Responsabilidades

| Módulo | Responsabilidad | Invariante que sostiene |
|---|---|---|
| `listar_convocatorias.py` | Descarga la lista de `numeroConvocatoria` recorriendo todas las páginas de `/convocatorias/busqueda` (regiones 1–87). | Único punto que pagina la búsqueda. |
| `datBBDD.py` | Punto central. `procesar_convocatorias()` parte los códigos en lotes de 50 (`procesar_lote()`): descarga de una en una y guarda por fases (UPSERT, documentos y **después** `scorer` y `embedder`), una sentencia por fase y lote, cada fase aislada. Devuelve `ok` / `no_canonica` / `no_existe` / `error` por código y clasifica los errores por etapa. `consultar_convotaria()` es un lote de 1. | El scoring necesita la fila ya insertada; el embedding actualiza esa misma fila. **No romper ese orden.** |
| `datBBDD._Cache` | Caché por ejecución, a nivel de módulo: órganos, `catalogo_items` y configuración activa de scoring. Se carga al primer uso con 3 sentencias. `buscar_organo_id()` y `buscar_o_insertar_catalogo()` solo van a la base de datos para crear lo que falta (el órgano, con un `SELECT` previo: `organos` no tiene restricción única). | Se lee una vez por ejecución, no por convocatoria. `reiniciar_cache()` la vacía (tests). |
| `get_organo.py` | Construye el catálogo completo de órganos BDNS (4 llamadas: `C`, `A`, `L`, `O`) como DataFrame. | Se cachea en `datBBDD._df_organos`: 4 llamadas por corrida, no por convocatoria. |
| `resolucion_fechas.py` | Parseo de `textInicio` / `textFin` (es/ca/gl) y cálculo de `estadoVigencia`. Sin dependencias de BD. | Testeable en aislado contra casos reales de la API. |
| `scorer.py` | Motor de reglas V1–V8 y clasificación. | **No importa `requests`.** Determinista y offline. |
| `historial.py` | V9: busca ediciones previas del mismo programa en BDNS. | Única parte del scoring con red; solo la llama `resolverHistorial.py`. |
| `embedder.py` | Embedding BGE-M3 normalizado de `descripcion` + bases reguladoras. | Singleton perezoso: el modelo se carga una vez por proceso, nunca por fila. |
| `registro_errores.py` | `Ejecucion(db, tarea)`: registra errores en `errores_procesamiento` y los cierra (`resuelto` / `descartado`). | Único escritor de la tabla. Nunca lanza: si falla, escribe por `stderr`. |

---

## 4. Modelo de datos

```mermaid
erDiagram
    ORGANOS ||--o{ CONVOCATORIAS : "organo_id"
    ORGANOS ||--o{ HISTORIAL_CACHE : "organo_id"
    CONVOCATORIAS ||--o{ DOCUMENTOS : "ON DELETE CASCADE"
    CONVOCATORIAS ||--o{ SCORING_RESULTS : "1 vigente + histórico"
    SCORING_RESULTS ||--o{ FEEDBACK : "scoring_id"
    CATALOGO_ITEMS ||--o{ CONVOCATORIAS : "finalidad_id · reglamento_id"
    CONVOCATORIAS |o--o{ ERRORES_PROCESAMIENTO : "ON DELETE SET NULL"

    ORGANOS {
        serial id PK "interno, FK de convocatorias"
        text nivel1_nivel2_nivel3
        smallint tipo "1..4"
        integer id_bdns_nivel3 "ID de BDNS, resuelto 1 vez"
    }
    CONVOCATORIAS {
        bigint id PK "id numerico BDNS"
        text codigo_bdns UK
        numeric presupuesto_total
        date fecha_fin_solicitud
        text estado_vigencia "Abierta|Cerrada|Pendiente|Indefinida|SinDatos"
        int_array sectores_regiones_benef "arrays M:N, sin tablas de union"
        numeric score_pct "desnormalizado"
        text nivel_scoring "azul|oportunidad|revisar|descartar"
        vector embedding "VECTOR(1024) BGE-M3"
    }
    SCORING_RESULTS {
        uuid id PK
        smallint v1_a_v9 "1..5 cada uno"
        numeric score_raw_y_pct
        jsonb pesos_snapshot "pesos usados en ESTE calculo"
        boolean es_vigente
        text v9_estado "pendiente|calculado|sin_organo|error"
        smallint v9_intentos
    }
    HISTORIAL_CACHE {
        serial id PK
        text titulo_normalizado UK "sin anio ni tildes"
        integer n_similares
        int_array anios_publicacion
        numeric tasa_ejecucion
        timestamptz calculado_at "TTL 30 dias"
    }
    SCORING_CONFIG {
        integer version
        jsonb pesos
        jsonb umbrales
        boolean activa "indice unico parcial: 1 sola activa"
    }
    LEARNING_RUNS {
        text tipo "loop_a|loop_b|ambos"
        jsonb pesos_y_umbrales_sugeridos
        text estado "pendiente|aprobado|rechazado"
    }
    ERRORES_PROCESAMIENTO {
        bigserial id PK
        uuid ejecucion_id "una por ejecucion de tarea"
        text tarea_y_etapa "8 etapas"
        text codigo_bdns
        integer documento_id "sin FK a proposito"
        text tipo_error_mensaje_traza
        jsonb contexto
        text estado "pendiente|resuelto|descartado"
    }
```

### Decisiones de esquema relevantes

- **Arrays `INTEGER[]` con índices GIN** en lugar de cinco tablas de unión para
  sectores, regiones, beneficiarios, instrumentos y objetivos.
- **`score_pct` y `nivel_scoring` desnormalizados** en `convocatorias` para que
  el listado del dashboard no haga JOIN (`idx_conv_dashboard`: index-only scan
  parcial sobre `procesada = TRUE`).
- **Versionado del scoring:** cada recálculo marca la fila anterior
  `es_vigente = FALSE` e inserta una nueva. `pesos_snapshot` guarda los pesos
  aplicados, no una referencia a la config, para que un cambio de configuración
  no reinterprete cálculos pasados.
- **FTS en español** (`to_tsvector('spanish', descripcion)`) e **índice HNSW**
  con `vector_cosine_ops`, que casa con `normalize_embeddings=True`: con
  vectores normalizados el coseno equivale al producto punto.
- `scoring_config`, `feedback` y `learning_runs` existen en el esquema, pero
  **este repositorio solo lee `scoring_config`** (`cargar_config_activa()`).
  Las escrituras son competencia del proyecto de aprendizaje supervisado.

**Convención de migraciones:** `migrations/NNN_descripcion.sql`, numeradas, con
cabecera de comentario, `BEGIN;`…`COMMIT;` y un bloque `DO $$` de verificación.
`schema_init.sql` refleja el estado **final** del esquema (ya incluye 003, 006,
007, 008, 009 y 010); al añadir una migración hay que actualizarlo también.

- **`errores_procesamiento`** (migración 010): una fila por ocurrencia, sin
  deduplicar (la historia es la traza). `convocatoria_id` con FK
  `ON DELETE SET NULL`; `documento_id` **sin FK** para que el error siga
  identificando un documento ya borrado y se pueda descartar. Ver
  [Registro de errores y reproceso](#registro-de-errores-y-reproceso).

---

## 5. Flujo de ingesta (ruta caliente)

```mermaid
sequenceDiagram
    autonumber
    participant T as Tarea (convocatorias.py, …)
    participant LC as listar_convocatorias
    participant API as API BDNS
    participant DB as datBBDD
    participant RF as resolucion_fechas
    participant SC as scorer
    participant EM as embedder
    participant PG as PostgreSQL

    T->>LC: traer_convocatorias(params, ejecucion)
    LC->>API: GET /convocatorias/busqueda (todas las páginas)
    API-->>LC: [numeroConvocatoria, ...]
    LC-->>T: lista
    T->>DB: procesar_convocatorias(codigos, db, tipe, ejecucion)
    Note over DB,PG: 1ª vez en la ejecución: _Cache carga órganos,<br/>catalogo_items y configuración de scoring (3 SELECT)

    loop por lote de 50 (procesar_lote)
        opt solo Recientes
            DB->>PG: SELECT … codigo_bdns = ANY(lote): quita las ya guardadas
        end
        loop por convocatoria del lote, en secuencia
            DB->>API: GET /convocatorias?numConv=… (timeout 60 s, 5 intentos)
            API-->>DB: JSON de detalle
        end
        Note over DB: filtro: solo tipoConvocatoria<br/>"… - canónica"
        DB->>RF: resolver_fechas(dat, fechaRecepcion), por convocatoria
        RF-->>DB: fechaInicio / fechaFin · estadoVigencia
        Note over DB: órgano y catálogos desde la caché; solo lo nuevo<br/>va a PostgreSQL (y persiste organos.id_bdns_nivel3)

        DB->>PG: UPSERT convocatorias del lote (ON CONFLICT id DO UPDATE)
        DB->>PG: documentos: DELETE los que BDNS ya no lista<br/>+ INSERT ON CONFLICT (conv_id, url) DO NOTHING

        DB->>SC: calcular_resultado(dat, pesos, umbrales), por convocatoria
        Note over SC: V1–V8 sin red · V9 = 1 provisional<br/>v9_estado = 'pendiente'
        SC->>PG: guardar_lote: es_vigente=FALSE en anteriores + INSERT<br/>scoring_results + UPDATE convocatorias (una sentencia, CTE)

        DB->>EM: calcular_lote(textos): un encode para el lote
        EM->>PG: guardar_lote: UPDATE convocatorias.embedding

        DB->>PG: cierre de errores del lote<br/>(descartado · documentos borrados · resuelto)
    end
    DB-->>T: {codigo: ok / no_canonica / no_existe / error}
```

**Sentencias por lote.** Cada fase es una sentencia para todo el lote
(`Database.ejecutar_lote`, con `page_size` = tamaño del lote: en autocommit,
partirla haría que la fase dejara de ser atómica).

| Fase | Sentencias | Qué hace |
|---|---|---|
| Caché | 3 por **ejecución** | `organos`, `catalogo_items`, configuración activa de scoring |
| Filtro (solo `Recientes`) | 1 | `codigo_bdns = ANY(%s)`: no se pide a BDNS lo que ya está guardado |
| Órganos y catálogos | 0 (1–2 por cada uno nuevo) | Desde la caché; `INSERT` solo de lo que falta |
| UPSERT | 1 | `INSERT … VALUES … ON CONFLICT (id) DO UPDATE` |
| Documentos | 2 | `DELETE … url <> ALL(urls)` · `INSERT … ON CONFLICT DO NOTHING` |
| Scoring | 1 | CTE: desmarcar vigente + `INSERT scoring_results` + `UPDATE convocatorias` |
| Embedding | 1 | `UPDATE convocatorias … FROM (VALUES …)` |
| Cierre de errores | 2–3 | `descartado` (si hay `no_existe`/`no_canonica`), documentos borrados, `resuelto` |

Un lote sin incidencias cuesta 7 sentencias, sea de 5 o de 50 convocatorias
(antes, ~22 por convocatoria).

**Fallback por fase (`datBBDD._fase`).** Si la sentencia de una fase falla, la
fase se repite convocatoria a convocatoria: las que vuelven a fallar se
registran con su etapa (`upsert`, `scoring`, `embedding`) y el resto del lote
sigue. En consola sale `[lote] fase X: fallback a N convocatorias`. Las que
fallan en la preparación, el UPSERT o los documentos no se puntúan ni se
embeben; un fallo de scoring no impide el embedding.

**Tolerancia a fallos:** ningún error de una convocatoria corta la carga.
`procesar_lote()` registra en `errores_procesamiento` los fallos de
descarga (`descarga`, con el estado HTTP) y cualquier excepción hasta el UPSERT
y los documentos (`upsert`), y devuelve `error` para esa convocatoria.
`scorer` y `embedder` propagan sus excepciones; `procesar_lote()` ejecuta cada
fase con `_fase` (fallback convocatoria a convocatoria) y las
registra (`scoring` / `embedding`) sin deshacer el UPSERT (autocommit) y sin
saltarse el embedding. Una página del listado que falla se registra
(`listado`) y se sigue con las demás. Todo lo registrado en etapas
reprocesables se recupera con `reprocesarErrores.py`.

---

## 6. Motor de scoring

Nueve criterios de 1 a 5, cada uno con su peso. `score_pct` es el porcentaje
sobre el máximo posible; el nivel sale de los umbrales.

| Criterio | Qué mide | Peso | Fuente |
|---|---|---|---|
| V1 `tramitacion_estandarizada` | Cuántos expedientes siguen el mismo flujo | 1.0 | keywords + `tipoConvocatoria` + instrumento |
| V2 `volumen` | Beneficiarios potenciales | 1.2 | tipo de beneficiario + alcance geográfico |
| V3 `cuantia` | Presupuesto total | 1.0 | campo estructurado |
| V4 `intermediarios` | Fortaleza del canal intermediario | **1.4** | keywords + tipo de beneficiario |
| V5 `presupuesto_recurrente` | Longevidad del programa | 1.1 | keywords de fondos + presupuesto |
| V6 `cultura_gestion` | Cultura de gestión de subvenciones del sector | 1.1 | tipo de beneficiario + keywords |
| V7 `req_tecnicos` | Requisitos técnicos y certificaciones | 1.3 | keywords |
| V8 `plazo_cobro` | Plazo de cobro estimado | **1.4** | instrumento BDNS + keywords |
| V9 `historial` | Recurrencia histórica del programa | 1.3 | **API BDNS (diferido)** |

`MAXIMO_POSIBLE = Σ(5 × peso) = 54.0`

```
score_raw = Σ(criterio_k × peso_k)
score_pct = score_raw / Σ(5 × peso_k) × 100
```

| Nivel | Umbral | Color |
|---|---|---|
| 🟢 `azul` | ≥ 80 % | `#1D9E75` |
| 🔵 `oportunidad` | 65–80 % | `#378ADD` |
| 🟡 `revisar` | 50–65 % | `#EF9F27` |
| 🔴 `descartar` | < 50 % | `#E24B4A` |

Los pesos y umbrales se leen de `scoring_config WHERE activa = TRUE` una sola
vez por ejecución (caché de `datBBDD`); si no hay fila activa, `scorer` cae a
`PESOS_DEFAULT` / `UMBRALES_DEFAULT`.

**Estrategia por capas.** Cada criterio resuelve en cascada: keywords de alta
señal primero, luego campos estructurados de BDNS (más fiables que el texto
libre), luego el instrumento como proxy y, por último, un default conservador.
Las listas de keywords están validadas contra 23.834 registros reales de BDNS.

---

## 7. V9 desacoplado de la ingesta

Es la decisión arquitectónica más importante del repositorio.

**Problema.** `buscar_historial_previo()` hace 1–3 llamadas HTTP a BDNS por
convocatoria. Vivía dentro de `scorer.calcular_y_guardar()`, en la ruta caliente
de la ingesta (`databaseInsert()`, hoy `procesar_convocatorias()`). Con `pageSize=10000` en «Traer todas las convocatorias»
eso multiplicaba el tiempo de ingesta y arriesgaba que BDNS bloqueara la IP.

**Solución.** La ingesta guarda V9 provisional (=1, conservador) y marca la fila
como pendiente. Un proceso aparte, con su propio horario, por lotes y con
throttling, resuelve el historial real y **completa la misma fila**: no crea una
versión nueva.

### Dos IDs de órgano, no confundir

| Campo | Qué es | Uso |
|---|---|---|
| `organos.id` | `SERIAL` interno propio | FK de `convocatorias.organo_id` |
| `organos.id_bdns_nivel3` | ID que BDNS usa para ese organismo en su propio catálogo | El único que entiende `?organos=X` en `/convocatorias/busqueda`, que es lo que necesita V9 |

No hay relación aritmética entre ambos. `id_bdns_nivel3` se resuelve **por
texto** (comparando `nivel3` contra el catálogo cacheado `df_organos`) **una
sola vez por órgano, dentro de `datBBDD.buscar_organo_id()`**, y se persiste.

### Máquina de estados de `v9_estado`

```mermaid
stateDiagram-v2
    [*] --> pendiente: scorer.calcular_y_guardar()<br/>V9 = 1 provisional

    pendiente --> sin_organo: id_bdns_nivel3 IS NULL<br/>(JOIN, sin tocar BDNS)
    pendiente --> calculado: historial resuelto<br/>recalcular_con_historial()
    pendiente --> error: HistorialBDNSError<br/>v9_intentos += 1

    error --> calculado: reintento correcto
    error --> error: reintento fallido
    error --> [*]: v9_intentos >= 5<br/>deja de reintentarse

    calculado --> [*]
    sin_organo --> [*]
```

### Flujo de `resolverHistorial.py`

```mermaid
sequenceDiagram
    autonumber
    participant RH as resolverHistorial
    participant PG as PostgreSQL
    participant H as historial.py
    participant API as API BDNS

    RH->>PG: UPDATE a 'sin_organo' donde id_bdns_nivel3 IS NULL
    RH->>PG: SELECT lote (200) JOIN organos<br/>v9_estado IN ('pendiente','error')<br/>AND v9_intentos < 5

    loop por fila del lote
        RH->>PG: leer historial_cache (organo_id + titulo_normalizado)
        alt cache hit (menos de 30 días)
            PG-->>RH: historial cacheado
        else cache miss
            RH->>RH: sleep(0.5 s) — throttling
            RH->>H: buscar_historial_previo(id_bdns_nivel3, titulo)
            H->>API: GET /convocatorias/busqueda?organos=…&descripcion=…
            H->>API: GET /convocatorias (presupuesto de las 2 ediciones recientes)
            API-->>H: n_similares · años · tasa_ejecucion
            H-->>RH: historial
            RH->>PG: UPSERT historial_cache
        end
        RH->>RH: recalcular_con_historial(v1..v8, historial,<br/>pesos_snapshot de la fila, umbrales activos)
        RH->>PG: UPDATE scoring_results (v9, score, nivel, 'calculado')
        RH->>PG: UPDATE convocatorias (score_pct, nivel_scoring)
    end
```

`recalcular_con_historial()` reutiliza el `pesos_snapshot` **de esa fila**, no la
config activa actual, que pudo cambiar mientras la convocatoria esperaba en la
cola. Los umbrales sí son los activos: no hay `umbrales_snapshot` en el esquema.

**Doble cacheado que hace esto viable:**

1. `organos.id_bdns_nivel3` — resolución por texto, una vez por órgano,
   persistida en columna.
2. `historial_cache` — resultado de BDNS por `organo_id` + título normalizado
   (sin año, sin tildes, sin puntuación), TTL 30 días. Las ediciones sucesivas
   de un mismo programa comparten entrada.

> ⚠️ **Trampa a no repetir.** Si se añade otro sitio que llame a
> `historial.buscar_historial_previo()` o a `datBBDD.get_id_organo_bdns()`
> directamente desde la ingesta o desde el resolver —en vez de leer
> `organos.id_bdns_nivel3` ya persistido— se reintroduce el cuello de botella y
> la fragilidad de matching que todo esto resolvió. Las diferencias de
> mayúsculas, tildes y espacios entre el endpoint de convocatorias y el de
> organismos de BDNS pueden hacer fallar el match **en silencio**.

---

## 8. Capa semántica (embeddings)

- Modelo **BGE-M3**, 1024 dimensiones, `normalize_embeddings=True`.
- Texto embebido: `descripcion` + `descripcionBasesReguladoras`, unidos por
  salto de línea (`embedder._texto_para_embedder()`).
- Índice HNSW con `vector_cosine_ops` (`m=16`, `ef_construction=64`).

**Dos caminos, un mismo texto:**

| Camino | Cuándo | Entorno |
|---|---|---|
| `keywords/embedder.py` | Por convocatoria, en la ingesta | Dentro del robot · torch CPU |
| `scripts/backfill_embeddings.py` | Backfill masivo, reanudable (`WHERE embedding IS NULL`) | **Fuera** del robot · torch con CUDA |

> ⚠️ Ambos deben construir **el mismo texto**. Si cambia uno y no el otro, la
> tabla acaba con embeddings de dos criterios distintos mezclados y la búsqueda
> semántica degrada sin dar ningún error.

> Las versiones de ML (torch, transformers, sentence-transformers…) están
> fijadas juntas en `requirements.txt`. Subirlas solo tras probar la carga del
> modelo.

---

## 9. Tareas y operativa

| Tarea | Entrypoint | Qué hace | Carga de red |
|---|---|---|---|
| Traer todas las convocatorias | `convocatorias.py` | Ingesta completa, `pageSize=10000` | Alta |
| Traer convocatorias recientes | `convRecientes.py` | Ventana D-1; **solo inserta si no existe** | Media |
| Traer convocatorias por fecha | `convocatoriasFecha.py` | Rango `--desde` / `--hasta` por argumentos | Media |
| Actualizar convocatorias | `updateConvoca.py` | Cierra las abiertas con `fecha_fin` vencida | Ninguna |
| Revisar en BDNS | `updateInfo.py` | Cadencia por estado y `revisada_at` (diario / 7 / 30 días), tope `--limite 2000`, huella `bdns_hash` para no reescribir lo que no cambió | Controlada (0,5 s entre convocatorias) |
| Resolver historial V9 | `resolverHistorial.py` | Lotes de 200, throttling 0,5 s, tope 5 intentos | Controlada |
| Reprocesar errores | `reprocesarErrores.py` | Vuelve a pedir a BDNS las convocatorias con errores pendientes (`--limite 200`, `--max-intentos 3`, `--codigo`, `--dry-run`) | Controlada (0,5 s entre convocatorias) |
| Ingesta de documentos | `ingest_documentos.py` (docker) | Documentos de abiertas → `documento_chunks`; registra cada documento que falla | Descarga de PDFs |
| Estandarizar convocatorias | `estandarizarConvocatorias.py` | Manual, sin horario: ficha JSON v2 con un LLM (`--codigo` o `--pendientes --limite N`, `--fecha-analisis`) | 1 llamada LLM por convocatoria pendiente |

**Estandarización** (`keywords/preprocesado_texto.py` → `llm_estandarizador.py`
→ `ficha_estandarizada.py`, orquestado por `keywords/estandarizacion.py`):
universo = abiertas con beneficiario BDNS `2`, `3` o `4` (por `catalogo_items.codigo`)
y scoring vigente `azul` u `oportunidad` (`scoring_results.nivel_asignado`),
de la más reciente a la más antigua (`fecha_recepcion DESC`),
y todos sus documentos relevantes troceados; preprocesado determinista (fuera
formularios y duplicados, preferencia por castellano, unión sin solape,
limpieza de índice/cabeceras/preámbulo, tope por caracteres con selección por
densidad de términos); una llamada a OpenRouter con `json_schema` estricto,
validación Pydantic y un reintento; citas comprobadas en código. Pendiente =
sin fila, `error`, o cambio de `hash_texto`, `schema_version` o
`version_prompt`. Evaluación sin base: `scripts/evaluar_estandarizacion.py`.
La ficha es la v2 (`schema_version` 2.0, prompt `estandarizacion_v2`): el esquema
completo del prompt de la plataforma IDR para una convocatoria, con las
garantías de v1 (cita comprobada, confianza por bloque, catálogo cerrado de
`campo`, INE, tamaños de empresa). El estado a fecha de análisis lo devuelve el
LLM y no entra en `hash_texto`: es una foto a `fecha_analisis`, refrescable con
`--forzar`.

Cada tarea abre y cierra su propia conexión (`conect_database()` /
`db.close()`, en un `finally`). Se lanzan con el Python del `.venv`
(ver README).

**Parámetros de `resolverHistorial.py`:** `LOTE = 200`, `TOPE_INTENTOS = 5`,
`THROTTLE_SEGUNDOS = 0.5`, `TTL_CACHE = 30 días`.

### Registro de errores y reproceso

Cada tarea crea una `Ejecucion(db, '<tarea>')` (`keywords/registro_errores.py`),
la pasa hacia abajo y al terminar imprime, en un `finally`,
`ejecución <uuid>: N errores registrados`. `registrar()` acepta una excepción
(tipo y traza salen de ella) o un texto con `tipo_error`; trunca a 8.000
caracteres y nunca lanza. Va por la conexión en autocommit: el INSERT del error
no depende de la sentencia que falló.

| Etapa | Productor | Ciclo |
|---|---|---|
| `descarga`, `upsert`, `anuncio`, `scoring`, `embedding` | `datBBDD` (cargas, `updateInfo`, reproceso) | Reprocesables por convocatoria: los cierra la siguiente tarea que la procese |
| `documento` | `ingest_documentos.py` | Ciclo propio (abajo): re-guardar la convocatoria no arregla un PDF |
| `listado` | `listar_convocatorias` | No reprocesable: el reproceso lista sus parámetros para relanzar `convocatoriasFecha.py` |
| `cierre` | `updateConvoca.py`, `updateInfo.py` | No reprocesable |
| `historial_v9` | `resolverHistorial.py` | Lo resuelve el propio resolver al calcular V9 (su reintento por `v9_estado` no cambia) |

**Cierre según el resultado de `procesar_convocatorias()`** (por convocatoria; una sentencia por estado para todo el lote):

| Resultado | Etapas reprocesables | `documento` |
|---|---|---|
| `ok` | `resuelto` | Solo los de documentos borrados pasan a `descartado` |
| `no_canonica`, `no_existe` | `descartado` | Todos los de la convocatoria pasan a `descartado` |
| `error` en scoring o embedding | siguen `pendiente` | Solo los de documentos borrados pasan a `descartado` |
| `error` en descarga o UPSERT | siguen `pendiente` | Sin cambios |

`updateInfo.py` solo marca `Cerrada` con `no_canonica` / `no_existe`: un BDNS
caído ya no cierra convocatorias abiertas.

**Ciclo de los errores `documento`:**

```mermaid
stateDiagram-v2
    [*] --> pendiente: la ingesta falla (descarga con estado HTTP,<br/>extracción/OCR o sin texto)
    pendiente --> pendiente: vuelve a fallar (fila nueva)
    pendiente --> resuelto: la ingesta lo procesa<br/>(commit de chunks, luego cierre)
    pendiente --> descartado: BDNS ya no lo lista<br/>(datBBDD._guardar_documentos lo borra)
    pendiente --> agotado: 3 pendientes (MAX_INTENTOS_DOCUMENTO)
    agotado --> resuelto: cierre manual (README)
    note right of agotado
        sigue 'pendiente' en la tabla; la ingesta
        ya no lo selecciona y el reproceso lo lista
    end note
```

La ingesta no selecciona documentos con `MAX_INTENTOS_DOCUMENTO` (3) o más
errores pendientes, ni con alguno `descartado`. `datBBDD._guardar_documentos` borra los
documentos que BDNS ya no lista también cuando la API devuelve la convocatoria
**sin** documentos.

**Flujo de `reprocesarErrores.py`:**

1. Sin BDNS (no con `--dry-run`): descarta los errores `documento` de
   documentos que ya no existen y resuelve los de documentos que ya tienen
   chunks.
2. Selección en una consulta: `codigo_bdns` con pendientes en etapas
   reprocesables, más los que tienen errores `documento` en documentos por
   debajo del tope; se omiten las convocatorias con `--max-intentos` errores
   pendientes del propio reproceso (salvo con `--codigo`). Por error más
   antiguo, con `LIMIT`.
3. Todas juntas, `procesar_convocatorias(codigos, db, 'Reproceso', ejecucion,
   pausa=0.5)` (UPSERT aunque exista, en lotes de 50), con 0,5 s entre cada
   dos peticiones a BDNS, también entre lotes.
4. Resumen: reprocesadas, resueltas, con error, `no_existe`, `no_canonica`,
   omitidas; errores `documento` descartados y pendientes; listado de errores
   de `listado` pendientes y de documentos agotados.

---

## 10. Principios de diseño vigentes

1. **La ruta caliente no espera a la red ajena.** Todo lo que requiera llamadas
   HTTP adicionales por fila sale de la ingesta a un proceso por lotes con
   throttling. V9 es el caso de referencia.
2. **Resolver una vez, persistir.** Toda correspondencia frágil por texto
   (órgano ↔ `id_bdns_nivel3`) se resuelve en un único sitio y se guarda en
   columna. Repetirla en un segundo sitio duplica el punto de fallo silencioso.
3. **Lógica pura separable.** `scorer.py` y `resolucion_fechas.py` no importan
   `requests` ni tocan la BD: se prueban en aislado con casos reales.
4. **Los cálculos se versionan con su contexto.** `pesos_snapshot` viaja con cada
   fila de `scoring_results`; cambiar la configuración no reinterpreta el pasado.
5. **Fallar sin bloquear, y dejar constancia.** Un error de una convocatoria o
   de un documento se registra en `errores_procesamiento` y no aborta el resto
   de la ejecución; registrar nunca lanza. Lo reprocesable se recupera con
   `reprocesarErrores.py`, por el mismo camino que la carga.
6. **Idempotencia en todo.** UPSERT por `id`, `ON CONFLICT DO NOTHING` en
   documentos, backfills con `WHERE … IS NULL`. Cualquier tarea se puede
   relanzar sin efectos duplicados.

---

## 11. Límites conocidos

- **Sin transacción por lote.** `keywords/db.py` opera en autocommit: cada
  fase de un lote es una sentencia atómica, pero el lote no. Un fallo en una
  fase puede dejar convocatorias insertadas sin scoring o sin embedding; queda
  registrado y se recupera con `reprocesarErrores.py`. Si el proceso muere a
  mitad de lote, las fases ya ejecutadas quedan hechas para todo el lote y las
  siguientes sin hacer, sin registro: la siguiente carga o el reproceso las
  vuelve a guardar.
- **La caché de `datBBDD` vive toda la ejecución.** La configuración de
  scoring leída al empezar se usa para todas las convocatorias de esa carga,
  aunque un administrador la cambie a mitad (`pesos_snapshot` deja constancia
  de cuál se usó). En tests hay que llamar a `datBBDD.reiniciar_cache()` en
  `setUp`, o un test verá los órganos y catálogos que cargó otro.
- **`errores_procesamiento` no se purga.** Un BDNS caído durante una carga
  registra una fila por convocatoria; el reproceso las agrupa por
  `codigo_bdns` y tiene `--limite`.
- **`convocatorias.py` tiene un `break`** que procesa solo la primera
  convocatoria del listado. Pendiente de revisar aparte.
- **El modo `Recientes` no actualiza.** Si la convocatoria ya existe, sale sin
  tocarla; refrescar es competencia de `updateInfo.py`.
- **`historial_cache` no se purga.** El TTL se evalúa en lectura, pero las
  entradas caducadas permanecen en la tabla.
- Las tablas `feedback` y `learning_runs`, y las escrituras de `scoring_config`,
  están definidas en el esquema pero **no tienen productor en este repositorio**.

---

## 12. Antes de tocar nada

- Preguntar antes de modificar el esquema de la BD.
- Trabajar en rama de git; mostrar el diff y esperar aprobación.
- Nunca commitear credenciales ni el DSN: `.env` o variable de entorno.
- Antes de una migración o un backfill: **`pg_dump`**.
- Si se añade una migración, actualizar también `schema_init.sql`.
