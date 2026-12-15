# Océano Azul — Robot de convocatorias (BDNS)

Robot de extracción diaria del **Sistema Nacional de Publicidad de Subvenciones
y Ayudas Públicas (BDNS)**. Descarga las convocatorias desde la API pública, las
guarda en PostgreSQL, las puntúa con el scoring «Océano Azul» (criterios V1–V9,
por reglas, sin LLM) y calcula su **embedding semántico BGE-M3**, que es la base
de la búsqueda semántica / RAG que consumen otros proyectos.

> Documentación técnica detallada (diagramas, modelo de datos, decisiones de
> diseño): [`ARQUITECTURA.md`](ARQUITECTURA.md).

---

## Índice

1. [Alcance](#alcance)
2. [Pipeline](#pipeline)
3. [Requisitos y librerías](#requisitos-y-librerías)
4. [Instalación](#instalación)
5. [Configuración (Vault)](#configuración-vault)
6. [Base de datos](#base-de-datos)
7. [Ejecución de las tareas](#ejecución-de-las-tareas)
8. [Errores y reproceso](#errores-y-reproceso)
9. [Programación diaria](#programación-diaria)
10. [Motor de scoring V1–V9](#motor-de-scoring-v1v9)
11. [V9: historial desacoplado de la ingesta](#v9-historial-desacoplado-de-la-ingesta)
12. [Embeddings (BGE-M3)](#embeddings-bge-m3)
13. [Búsqueda semántica y RAG](#búsqueda-semántica-y-rag)
14. [Estructura del proyecto](#estructura-del-proyecto)
15. [Buenas prácticas y trampas conocidas](#buenas-prácticas-y-trampas-conocidas)

---

## Alcance

Este repositorio trabaja **a nivel convocatoria** y debe seguir siendo ligero y
rápido.

| Incluido | Fuera de alcance (otro proyecto) |
|---|---|
| Ingesta desde la API BDNS | Recuperación híbrida y reranking |
| UPSERT en PostgreSQL | LLM en la ingesta diaria |
| Scoring V1–V9 por reglas (offline) | API HTTP y frontend |
| Embedding BGE-M3 de cada convocatoria | PDF / OCR en el entorno rcc del robot |
| Resolución diferida del historial V9 | |
| Estandarización manual con LLM (lee `documento_chunks`) | |
| Ingesta de documentos → `documento_chunks` (`ingest_documentos.py`, **solo en docker**) | |

---

## Pipeline

```
                     ┌───────────── keywords/datBBDD.py::procesar_convocatorias() (lotes de 50) ────┐
API BDNS  ──────►    │  UPSERT convocatorias  ──►  scoring V1–V8  ──►  embedding BGE-M3              │
(listar_convocatorias)│  (+ órgano, catálogos,     (V9 = 1 provisional,  (descripción + bases        │
                     │   documentos, fechas)       v9_estado=pendiente)   reguladoras → VECTOR(1024)) │
                     └──────────────────────────────────────────────────────────────────────────────┘

resolverHistorial.py (horario propio)  ──►  V9 real contra BDNS (por lotes, caché, throttling)
                                             └─► completa la misma fila de scoring_results
```

Las convocatorias se procesan **en lotes de 50**: los detalles se piden a BDNS
de uno en uno, en secuencia, y después cada fase (UPSERT, documentos, scoring,
embedding, cierre de errores) es **una sentencia para todo el lote**. Órganos,
catálogos y configuración de scoring se leen una vez por ejecución. Así un lote sin
incidencias cuesta 7 sentencias, sea de 5 o de 50 convocatorias, en vez de ~22
por convocatoria.

El orden **UPSERT → scoring → embedding** es obligatorio: el scoring necesita la
fila insertada y el embedding actualiza esa misma fila. Si la sentencia de una
fase falla, esa fase se repite convocatoria a convocatoria: solo la que falla se
registra, y el resto del lote se guarda. Un error en scoring o embedding
**no** interrumpe la ingesta del resto de convocatorias.

---

## Requisitos y librerías

- **Robocorp**: entorno rcc con **Python 3.10** (`conda.yaml`), tareas en
  `robot.yaml` (funciones de `tareas.py`). Se ejecuta con Robocorp Code (VS
  Code), `rcc run` o un Worker de Control Room.
- **Windows**.
- **PostgreSQL 15+** con las extensiones `vector` (pgvector) y `uuid-ossp`.
- **Docker Desktop con GPU** para la ingesta de documentos y **Ollama** para la
  clasificación de bloques, en la máquina que ejecute el proceso completo.
- Acceso a Internet: API BDNS, OpenRouter y, la primera vez, Hugging Face
  (descarga del modelo BGE-M3, ~2,2 GB).

Dependencias (`conda.yaml`, versiones fijadas; `requirements.txt` lleva las
mismas para entornos fuera de rcc, como el venv con GPU del backfill):

| Librería | Uso |
|---|---|
| `robocorp` | Tareas (`robocorp.tasks`), log, Vault y work items |
| `requests` | Cliente de la API BDNS y de OpenRouter |
| `psycopg2-binary` | Conexión PostgreSQL (`keywords/db.py`) |
| `pgvector` | Adaptador de vectores (solo `scripts/backfill_embeddings.py`) |
| `python-dotenv` | `.env` opcional (desarrollo local y scripts fuera de rcc) |
| `pandas` | Catálogo de órganos BDNS y utilidades de datos |
| `pydantic` | Esquema y validación de la ficha estandarizada |
| `sentence-transformers` | Carga y ejecución del modelo BGE-M3 |
| `transformers`, `tokenizers`, `huggingface_hub`, `safetensors` | Dependencias del modelo |
| `torch` | Inferencia (build CPU para el robot; CUDA para el backfill) |
| `numpy` | Vectores |

> Las versiones de ML (torch, transformers, sentence-transformers…) están
> probadas juntas. Si se suben, comprobar antes que el modelo carga y pasar la
> tarea **Tests**.

---

## Instalación

rcc construye el entorno de `conda.yaml` la primera vez que se ejecuta una
tarea. Para comprobarlo:

```powershell
rcc run -t "Tests"
```

La imagen de la ingesta de documentos se construye aparte, una vez:
`docker compose build ingesta`.

---

## Configuración (Vault)

Las credenciales y la configuración van en el secreto **`oceano_azul`** del
Vault de Control Room, con una clave por variable (los mismos nombres que en
`.env.example`). `tareas.py` lee el secreto y pasa cada clave al script como
variable de entorno; si no puede leerlo, la tarea falla. Para ejecutar en local
con el Vault, conectar Robocorp Code al workspace de Control Room.

Un `.env` en la carpeta (ignorado por git) sigue funcionando para desarrollo
local y para los scripts que corren fuera de rcc (`scripts/`,
`backup_oceano_azul.bat`), pero las variables del Vault mandan sobre él.

| Variable | Uso | Por defecto |
|---|---|---|
| `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | Conexión del robot y de la ingesta de documentos (`keywords/db.py`) | `oceano_azul`, `postgres`, —, `localhost`, `5432` |
| `DB_SSLMODE` | `sslmode` de libpq (opcional; p. ej. `require`) | sin definir → `prefer` |
| `OCEANO_DSN` | DSN completo para los scripts de `scripts/` (la ingesta de documentos ya no lo usa) | — |
| `BGE_MODEL` | Modelo de embeddings | `BAAI/bge-m3` |
| `HF_TOKEN` | Token de Hugging Face (opcional) | — |
| `BACKFILL_BATCH` | Filas por lote en el backfill de embeddings | `128` |
| `OPENROUTER_API_KEY` | Clave del LLM (estandarización); obligatoria salvo con `simulado` | — |
| `LLM_PROVEEDOR` | `openrouter` o `simulado` (sin red ni coste) | `openrouter` |
| `LLM_BASE_URL` | API compatible con OpenAI | `https://openrouter.ai/api/v1` |
| `LLM_MODELO` | Modelo de la estandarización | `deepseek/deepseek-v4.1-flash` |
| `ESTANDARIZACION_MAX_CARACTERES` | Tope de texto enviado (10.000–1.000.000) | `240000` |
| `ESTANDARIZACION_NIVELES` | Niveles de scoring que entran en `--pendientes` (separados por comas) | `azul,oportunidad` |

**Nunca** commitear `.env`, credenciales ni el DSN.

---

## Base de datos
Tablas principales:

| Tabla | Contenido |
|---|---|
| `convocatorias` | Convocatoria BDNS; incluye `score_pct`, `nivel_scoring` (desnormalizados) y `embedding VECTOR(1024)` |
| `organos` | Órganos convocantes; `id` interno y `id_bdns_nivel3` (ID de BDNS, para V9) |
| `documentos` | Documentos adjuntos de cada convocatoria (UPSERT por `convocatoria_id, url`) |
| `scoring_results` | V1–V9, `score_raw`, `score_pct`, nivel, `pesos_snapshot`, `v9_estado` |
| `historial_cache` | Caché de historial V9 por órgano + título normalizado (TTL 30 días) |
| `errores_procesamiento` | Una fila por error del robot: etapa, tarea, `ejecucion_id`, convocatoria/documento, tipo, estado HTTP, mensaje, traza, contexto y estado `pendiente`/`resuelto`/`descartado` (migración 010; ver [Errores y reproceso](#errores-y-reproceso)) |
| `convocatoria_estandarizacion` | Ficha JSON v2 (`schema_version` 2.0) por convocatoria (LLM) con trazabilidad: versiones, modelo, `hash_texto`, estado, tokens y coste (migración 009) |
| `scoring_config` | Pesos y umbrales activos (este repo solo los **lee**) |
| `feedback`, `learning_runs` | Aprendizaje supervisado (sin productor en este repo) |

Diagrama base de datos:
![Captura de pantalla diagrama base de datos](diagrama_database.pgerd.png)

---

## Ejecución de las tareas

Tareas de `robot.yaml` (`rcc run -t "<nombre>"`, Robocorp Code o Control Room).
Cada una ejecuta el script en un proceso aparte con las credenciales del Vault;
un código de salida distinto de 0 hace fallar la tarea. Los límites por
ejecución son constantes de `tareas.py`.

| Tarea | Script | Para qué |
|---|---|---|
| Proceso completo de ingesta | (los 9 pasos) | **Ejecución diaria**: convRecientes, reprocesarErrores, updateInfo, updateConvoca, resolverHistorial, ingesta de documentos (docker), clasificarBloques, resumirConvocatorias y estandarización. Si un paso falla, no ejecuta los siguientes |
| Traer convocatorias recientes | `convRecientes.py` | Desde la última guardada (-2 días) hasta hoy |
| Traer todas las convocatorias | `convocatorias.py` | Carga histórica completa |
| Traer convocatorias por fecha | `convocatoriasFecha.py` | Rango concreto: work item `{"desde": "dd/mm/aaaa", "hasta": "dd/mm/aaaa"}` |
| Reprocesar errores | `reprocesarErrores.py --limite 200` | Vuelve a pedir a BDNS las convocatorias con errores pendientes (ver [Errores y reproceso](#errores-y-reproceso)) |
| Actualizar informacion | `updateInfo.py --limite 2000` | Revisión en BDNS por cadencia: abiertas/pendientes a diario, indefinidas/sin datos y cerradas recientes con fin calculado cada 7 días, el resto cada 30 |
| Actualizar convocatorias | `updateConvoca.py` | Recalcula el estado de vigencia por fechas (sin red) |
| Resolver historial V9 | `resolverHistorial.py` | Calcula V9 por lotes |
| Ingesta de documentos (docker) | `docker compose run --rm ingesta` | Descarga, OCR, troceado y embedding de los documentos → `documento_chunks` (docker con GPU, ver abajo) |
| Clasificar bloques | `clasificarBloques.py --pasada diaria` | Bloque de la ficha de los fragmentos nuevos (Ollama local) |
| Resumir convocatorias | `resumirConvocatorias.py` | Título, resumen y objetivo de las nuevas (OpenRouter) |
| Estandarizar convocatorias | `estandarizarConvocatorias.py --pendientes --limite 20` | Ficha JSON con LLM de las pendientes |
| Tests | `python -m unittest discover tests` | Batería de tests en el entorno rcc (sin Vault ni base) |

La sugerencia de procedimiento (`sugerirProcedimiento.py`) está retirada desde
el 2026-12-14: su tarea está comentada en `robot.yaml` y `tareas.py`.

Para las opciones manuales de un script (`--codigo`, `--dry-run`, `--ensayo`,
`--prueba`…), ejecutarlo en el entorno rcc: `rcc task shell` y después
`python <script>.py ...`. En esa consola el Vault no se lee: hace falta un
`.env` local.

La estandarización no tiene horario: necesita la migración 009 y la tabla
`documento_chunks` (la genera `ingest_documentos.py`).

**Ingesta de documentos en docker.** `ingest_documentos.py` necesita PyMuPDF,
OCR (docTR/Tesseract) y torch con CUDA, que el entorno rcc del robot no instala a
propósito. Su imagen es `docker/Dockerfile.ingesta` (dependencias congeladas en
`docker/requirements-ingesta.txt`) y su servicio `ingesta` está en
`docker-compose.yml`, que toma las `DB_*` del entorno (en la tarea, del Vault)
o del `.env`. La primera vez:
`docker compose build ingesta`. Usa el volumen externo `oceano-data_hf_cache`,
donde ya están descargados BGE-M3 y docTR. En una máquina nueva, créalo antes:
`docker volume create oceano-data_hf_cache`.
`--prueba` no escribe en la base y deja `output/estandarizacion/<codigo>/entrada.json`
y `ficha.json`; cada ejecución deja `output/estandarizacion/resumen.json`.

La ficha sigue el esquema del prompt de extracción de la plataforma IDR
(`prompts/estandarizacion_v2.md`, `schema_version` 2.0): órgano convocante,
publicación, ámbito con códigos INE, procedimiento, presupuesto, cuantía,
líneas, beneficiarios, `criterios_elegibilidad` (catálogo cerrado de campos y
cita literal comprobada), unidad familiar, gastos, plazos, tramitación,
compatibilidad, recursos, `alertas_calidad` y `confianza` por bloque. Una ficha
por convocatoria BDNS (las líneas internas van en `lineas`).
`plazos.estado_a_fecha_analisis` y los días restantes son una **foto a
`fecha_analisis`** (hoy o `--fecha-analisis`): la fecha no vuelve pendiente
una convocatoria; para refrescarla, `--forzar`. Quien lea la ficha (la
plataforma IDR) debe usar los nombres de bloque v2.
Evaluación contra un golden set, sin base de datos:
`python scripts/evaluar_estandarizacion.py --conjunto <dir> [--proveedor simulado]`.

**Piloto de scoring con modelo local** (`scripts/piloto_scoring_tev.py`, manual):
puntúa V1, V4, V5, V6, V7 y V8 con un modelo de decisión de Ollama (por
defecto `tev1:4b`) sobre una muestra estratificada por nivel y lo compara con
las reglas. V2, V3 y V9 se quedan con reglas. Es **solo lectura**: no escribe en
la base. Requiere Ollama en marcha con el modelo descargado.

```bash
python scripts/piloto_scoring_tev.py [--n 100] [--semilla piloto] [--modelo tev1:4b] [--ollama-url http://localhost:11434]
python scripts/piloto_scoring_tev.py --evaluar output/piloto_scoring_tev/piloto_<fecha>.csv
```

El primero deja un CSV (`;`, para Excel) en `output/piloto_scoring_tev/` con la
nota y la confianza de cada criterio, y una columna `nivel_analista` vacía.
Cuando un analista la rellena (`azul`, `oportunidad`, `revisar` o
`descartar`), `--evaluar` compara el acierto de reglas y del modelo, sin base
de datos ni Ollama.

Pruebas: `python -m unittest discover -s tests` (sin base, sin red).

Cada tarea abre y cierra su propia conexión. Todas son **idempotentes**: se
pueden relanzar sin duplicar datos.

---

## Errores y reproceso

Cada error del robot queda en la tabla `errores_procesamiento` (migración 010),
una fila por ocurrencia. Lo escribe solo `keywords/registro_errores.py`, y
**registrar nunca interrumpe**: si la base de datos no responde, el error sale
por `stderr` y la tarea sigue. Cada tarea termina imprimiendo su
`ejecucion_id` y cuántos errores registró
(`ejecución 3f2c…: 2 errores registrados`).

| Etapa | Dónde | Se reprocesa |
|---|---|---|
| `descarga` | Detalle de BDNS: estado HTTP ≠ 200/204 o sin red en los 5 intentos | Sí |
| `upsert` | Fechas, órgano, catálogos, UPSERT o documentos | Sí |
| `anuncio` | Anuncios de diarios oficiales del detalle (el UPSERT ya está guardado) | Sí |
| `scoring`, `embedding` | `scorer` / `embedder` (el UPSERT ya está guardado) | Sí |
| `documento` | `ingest_documentos.py`: descarga, extracción/OCR o sin texto | Lo reintenta la ingesta (tope 3) |
| `listado` | Página de `/convocatorias/busqueda` | No: relanzar `convocatoriasFecha.py` |
| `cierre` | `updateConvoca.py` / `updateInfo.py` al cerrar | No |
| `historial_v9` | `resolverHistorial.py` | No (tiene su propio reintento) |

Una convocatoria defectuosa ya no corta la carga: se registra y se sigue con la
siguiente. Dentro de un lote de 50, si la sentencia de una fase falla, la fase
se repite convocatoria a convocatoria y solo la culpable queda registrada (en
consola sale `[lote] fase X: fallback a N convocatorias`). `updateInfo.py` solo cierra convocatorias cuando BDNS dice que no
existen (204) o no son canónicas; si BDNS falla, no toca su estado.

**`reprocesarErrores.py`** vuelve a pedir a BDNS cada convocatoria con errores
pendientes de `descarga`, `upsert`, `scoring` o `embedding` (agrupadas por
`codigo_bdns`, las de error más antiguo primero) y rehace UPSERT, scoring y
embedding por el mismo camino que la carga (en lotes, con 0,5 s entre cada dos
peticiones a BDNS). Si sale bien, sus errores pasan a
`resuelto`; si BDNS dice que ya no existe o no es canónica, a `descartado`.

```bash
python reprocesarErrores.py --dry-run          # qué se reprocesaría, sin BDNS ni escrituras
python reprocesarErrores.py                    # hasta 200 convocatorias
python reprocesarErrores.py --codigo 123456    # solo esa (sin tope de intentos)
```

| Opción | Por defecto | Qué hace |
|---|---|---|
| `--codigo C` | — | Reprocesa solo esa convocatoria (`codigo_bdns`); no aplica `--max-intentos` |
| `--limite N` | `200` | Máximo de convocatorias por ejecución |
| `--max-intentos N` | `3` | Omite las convocatorias con ya N errores pendientes del propio reproceso |
| `--dry-run` | — | Lista lo que se reprocesaría sin llamar a BDNS ni escribir nada |

Cuándo usarlo: después de una carga con errores (p. ej. BDNS caído un rato), o
antes de la carga completa para dejar limpia la cola. Espera 0,5 s entre
convocatorias. El resumen cuenta reprocesadas, resueltas, con error,
`no_existe`, `no_canonica` y omitidas por intentos, y lista lo que **no**
reprocesa solo: los errores de `listado` (con sus fechas, para relanzar
`convocatoriasFecha.py`) y los documentos agotados.

**Documentos.** La ingesta registra cada documento que falla (con el estado
HTTP si lo hay) y deja de intentarlo cuando acumula 3 errores pendientes o
tiene uno descartado. Al procesarlo bien, sus errores pasan a `resuelto`. El
reproceso también vuelve a pedir las convocatorias con errores de documento:
si BDNS ya no lista el documento, se borra y su error pasa a `descartado`; si
lo sigue listando, el error sigue pendiente para la ingesta. Para volver a
intentar a mano un documento agotado (sin borrar la traza):

```sql
UPDATE errores_procesamiento
SET estado = 'resuelto', cerrado_at = NOW(), cerrado_por_ejecucion = NULL  -- cierre manual
WHERE etapa = 'documento' AND estado = 'pendiente' AND documento_id = <id>;
```

Consultas útiles:

```sql
-- Errores de una ejecución (el id que imprime cada tarea)
SELECT etapa, codigo_bdns, tipo_error, http_status, mensaje
FROM errores_procesamiento WHERE ejecucion_id = '<uuid>' ORDER BY id;

-- Pendientes por etapa
SELECT etapa, count(*) FROM errores_procesamiento
WHERE estado = 'pendiente' GROUP BY etapa ORDER BY 2 DESC;
```

**Orden de despliegue:** migración 010 primero, código después. Sin la tabla,
las tareas siguen funcionando (el registro falla por `stderr`),
pero `ingest_documentos.py` la consulta al seleccionar y no procesa nada.

---

## Programación diaria

En Control Room: un proceso con la tarea **Proceso completo de ingesta**,
programado a diario (por ejemplo a las 06:00), en un Worker de la máquina que
tiene Docker con GPU y Ollama.

---

## Motor de scoring V1–V9

`keywords/scorer.py`. Nueve criterios de 1 a 5, cada uno con un peso. Es
**100 % offline** (no hace llamadas de red): reglas por capas → keywords de alta
señal, campos estructurados de BDNS, instrumento como proxy y, por último, un
valor conservador. Keywords validadas contra 23.834 registros reales de BDNS.

| Criterio | Qué mide | Peso |
|---|---|---|
| V1 `tramitacion_estandarizada` | Cuántos expedientes siguen el mismo flujo | 1.0 |
| V2 `volumen` | Beneficiarios potenciales | 1.2 |
| V3 `cuantia` | Presupuesto total | 1.0 |
| V4 `intermediarios` | Fortaleza del canal intermediario | 1.4 |
| V5 `presupuesto_recurrente` | Longevidad del programa | 1.1 |
| V6 `cultura_gestion` | Cultura de gestión de subvenciones del sector | 1.1 |
| V7 `req_tecnicos` | Requisitos técnicos y certificaciones | 1.3 |
| V8 `plazo_cobro` | Plazo de cobro estimado | 1.4 |
| V9 `historial` | Recurrencia histórica del programa (diferido) | 1.3 |

```
score_raw = Σ (criterio_k × peso_k)          máximo = Σ (5 × peso_k) = 54.0
score_pct = score_raw / máximo × 100
```

| Nivel | Umbral | Color |
|---|---|---|
| 🟢 `azul` | ≥ 80 % | `#1D9E75` |
| 🔵 `oportunidad` | 65–80 % | `#378ADD` |
| 🟡 `revisar` | 50–65 % | `#EF9F27` |
| 🔴 `descartar` | < 50 % | `#E24B4A` |

Pesos y umbrales se leen de `scoring_config WHERE activa = TRUE`, una vez por
ejecución de la tarea; si no hay
configuración activa se usan `PESOS_DEFAULT` / `UMBRALES_DEFAULT`. Cada cálculo
guarda los pesos usados en `pesos_snapshot`, de modo que cambiar la
configuración no reinterpreta cálculos pasados.

---

## V9: historial desacoplado de la ingesta

Calcular V9 requiere 1–3 llamadas a BDNS por convocatoria. Para no ralentizar la
ingesta ni arriesgar un bloqueo de IP:

1. **Ingesta:** `datBBDD.buscar_organo_id()` resuelve por texto y guarda
   `organos.id_bdns_nivel3` **una sola vez por órgano**.
2. **Scoring:** V1–V8 se calculan sin red; V9 se guarda provisional (=1) con
   `v9_estado = 'pendiente'`.
3. **`resolverHistorial.py`** (lotes de 200, 0,5 s entre llamadas, máx. 5
   intentos):
   - marca `sin_organo` las filas cuyo órgano no tiene `id_bdns_nivel3`;
   - para el resto consulta `historial_cache` (órgano + título normalizado,
     TTL 30 días) o, si no hay caché, llama a BDNS (`keywords/historial.py`);
   - completa **la misma fila** de `scoring_results` con
     `scorer.recalcular_con_historial()`, reutilizando su `pesos_snapshot`.

Estados de `v9_estado`: `pendiente` → `calculado` | `sin_organo` | `error`
(se reintenta hasta 5 veces).

> ⚠️ No llamar a `historial.buscar_historial_previo()` ni a
> `datBBDD.get_id_organo_bdns()` desde la ingesta ni desde el resolver: leer
> siempre `organos.id_bdns_nivel3` ya persistido.

---

## Embeddings (BGE-M3)

| Aspecto | Valor |
|---|---|
| Modelo | [`BAAI/bge-m3`](https://huggingface.co/BAAI/bge-m3) (multilingüe, bueno en español/catalán/gallego) |
| Dimensión | 1024 (`convocatorias.embedding VECTOR(1024)`) |
| Normalización | `normalize_embeddings=True` → coseno = producto punto |
| Texto embebido | `descripcion` + `\n` + bases reguladoras |
| Índice | HNSW, `vector_cosine_ops`, `m = 16`, `ef_construction = 64` |
| Librería | `sentence-transformers` |

**Dos caminos, mismo texto:**

- **En la ingesta** — `keywords/embedder.py::calcular_y_guardar()`: una
  convocatoria cada vez, torch CPU. El modelo se carga una sola vez por proceso
  (singleton perezoso).
- **Backfill masivo** — `scripts/backfill_embeddings.py`: para convocatorias ya
  cargadas sin vector (`WHERE embedding IS NULL`), por lotes y con GPU.
  Reanudable. Se ejecuta **fuera** del entorno del robot, en un venv aparte
  para no cambiar el torch CPU:

```powershell
py -3.13 -m venv .venv-gpu
.venv-gpu\Scripts\python.exe -m pip install -r requirements.txt
.venv-gpu\Scripts\python.exe -m pip install --force-reinstall torch==2.13.0 --index-url https://download.pytorch.org/whl/cu128   # ajustar cuXXX a tu CUDA
.venv-gpu\Scripts\python.exe -c "import torch; print(torch.cuda.is_available())"
.venv-gpu\Scripts\python.exe scripts/backfill_embeddings.py   # lee OCEANO_DSN de .env
```

Después del backfill, (re)crear el índice HNSW con la tabla ya poblada:

```sql
CREATE INDEX IF NOT EXISTS idx_conv_embedding
    ON convocatorias USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
```

> ⚠️ `embedder._texto_para_embedder()` y `texto_para_embedder()` del backfill
> deben construir **exactamente el mismo texto**. Si se cambia uno, cambiar el
> otro y regenerar los embeddings; si no, se mezclan vectores de dos criterios y
> la búsqueda degrada sin ningún error visible.

---

## Búsqueda semántica y RAG

Este robot deja preparada la **capa de recuperación a nivel convocatoria**:
vectores BGE-M3 normalizados con índice HNSW y un índice de texto completo en
español (`to_tsvector('spanish', descripcion)`). Los fragmentos de
documentos (`documento_chunks`) los genera `ingest_documentos.py`, en docker.
La recuperación híbrida, el reranking y la generación con LLM viven en otro
proyecto, que consume estas tablas.

Para consultar, la pregunta se codifica **con el mismo modelo y normalizada**:

```python
from sentence_transformers import SentenceTransformer
from keywords.db import conectar

model = SentenceTransformer("BAAI/bge-m3")
q = model.encode("ayudas para digitalización de pymes", normalize_embeddings=True)
q_pg = "[" + ",".join(f"{x:.8f}" for x in q) + "]"

db = conectar()
filas = db.query(
    """
    SELECT id, descripcion, score_pct, nivel_scoring,
           1 - (embedding <=> %s::vector) AS similitud
    FROM convocatorias
    WHERE embedding IS NOT NULL AND estado_vigencia = 'Abierta'
    ORDER BY embedding <=> %s::vector
    LIMIT 10
    """,
    data=(q_pg, q_pg),
)
```

- `<=>` es la distancia coseno de pgvector (usa el índice HNSW).
- Se puede combinar con filtros (vigencia, nivel, región…) y con el score
  Océano Azul para priorizar resultados.
- Búsqueda léxica equivalente:
  `WHERE to_tsvector('spanish', descripcion) @@ plainto_tsquery('spanish', '...')`.

---

## Estructura del proyecto

```
convocatorias.py            Tarea: traer todas las convocatorias
convRecientes.py            Tarea: traer recientes (ejecución diaria)
convocatoriasFecha.py       Tarea: traer por rango de fechas (--desde / --hasta)
robot.yaml                  Tareas Robocorp (llaman a tareas.py)
tareas.py                   Tareas: ejecuta cada script con el Vault; proceso completo y límites
conda.yaml                  Entorno rcc (Python 3.10 y dependencias)
updateConvoca.py            Tarea: cerrar convocatorias vencidas
updateInfo.py               Tarea: refrescar abiertas contra BDNS
resolverHistorial.py        Tarea: resolver V9 por lotes
reprocesarErrores.py        Tarea: reprocesar convocatorias con errores pendientes
ingest_documentos.py        Ingesta de documentos → documento_chunks (docker con GPU)
estandarizarConvocatorias.py Tarea manual: ficha JSON estandarizada con LLM
keywords/
  db.py                     Conexión PostgreSQL (psycopg2, autocommit, filas DictRow) + .env;
                            conectar_transaccional() para la ingesta de documentos
  registro_errores.py       Registro de errores en errores_procesamiento (nunca lanza)
  listar_convocatorias.py   Cliente de la API BDNS (paginación)
  datBBDD.py                Carga por lotes (procesar_convocatorias): UPSERT, documentos,
                            scoring y embedding por fases; caché de órganos y catálogos
  get_organo.py             Catálogo de órganos BDNS (DataFrame cacheado)
  resolucion_fechas.py      Parseo de fechas en texto libre (es/ca/gl) y estado de vigencia
  scorer.py                 Scoring V1–V9 (reglas + keywords, offline)
  historial.py              V9 contra BDNS (solo lo usa resolverHistorial.py)
  embedder.py               Embedding BGE-M3
  format_str.py             Utilidades de texto
  preprocesado_texto.py     Estandarización: limpieza determinista del texto (sin BD ni red)
  ficha_estandarizada.py    Estandarización: esquema Pydantic de la ficha v2, citas y estado
  llm_estandarizador.py     Estandarización: cliente OpenRouter + modo simulado (único código con LLM)
  estandarizacion.py        Estandarización: consultas, pendientes, bucle y guardado
variables/variables_.py     Catálogos (reglamentos, finalidades, instrumentos…)
prompts/                    Prompts versionados (estandarizacion_vN.md; no editar uno publicado)
scripts/
  backfill_embeddings.py    Backfill masivo de embeddings (GPU, fuera del robot)
  backfill_id_bdns_nivel3.py Backfill de organos.id_bdns_nivel3 (idempotente)
  evaluar_estandarizacion.py Evaluación campo a campo contra un golden set (sin BD)
  piloto_scoring_tev.py     Piloto: scoring con modelo local (Ollama) frente a reglas (solo lectura)
tests/                      Pruebas unittest (sin BD ni red) y mini golden set sintético
migrations/                 Cambios de esquema numerados y transaccionales
schema_init.sql             Esquema completo (estado final)
requirements.txt            Dependencias para entornos fuera de rcc (mismas versiones que conda.yaml)
.env.example                Claves del secreto oceano_azul del Vault (y de un .env local)
ARQUITECTURA.md             Documento de arquitectura
```

API usada: `https://www.infosubvenciones.es/bdnstrans/api`
(`/convocatorias`, `/convocatorias/busqueda`, `/organos`).

---

## Buenas prácticas y trampas conocidas

- **Autocommit a propósito** (`keywords/db.py`): un fallo de scoring o embedding
  no deshace el UPSERT ni deja la conexión abortada.
- **Documentos:** `datBBDD._guardar_documentos` usa `ON CONFLICT (convocatoria_id, url)`
  (índice único de la migración 006). No volver a DELETE + INSERT.
- **Una sentencia por fase y lote** (`Database.ejecutar_lote`, `page_size` =
  tamaño del lote): con autocommit, partir una fase en varias sentencias haría
  que no fuera atómica.
- **El modelo de embeddings no se carga por fila** (singleton).
- **`convRecientes.py` no actualiza** convocatorias existentes; eso lo hace
  `updateInfo.py`.
- **Solo `keywords/registro_errores.py` escribe en `errores_procesamiento`.**
  `scorer` y `embedder` propagan sus excepciones; las registra
  `datBBDD.procesar_lote` (helper `_fase`). Una llamada nueva a ellos debe capturarlas.
- Antes de modificar el esquema: preguntar, crear migración y actualizar
  `schema_init.sql`. Antes de una migración o backfill: **`pg_dump`**.
- Trabajar en rama de git; nunca commitear credenciales.
