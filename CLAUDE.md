# Océano Azul — Robot de convocatorias (contexto para Claude Code)

## Qué es
Robot de extracción diaria del BDNS (subvenciones públicas españolas).
Alcance de ESTE repositorio: **extracción + persistencia + scoring + embedding
a nivel convocatoria**. Nada más.

Pipeline: API BDNS → UPSERT PostgreSQL → scoring V1–V9 (reglas) → embedding BGE-M3.

## Fuera de alcance (a propósito)
No vive aquí, y no debe añadirse sin decidirlo antes:
- Recuperación híbrida, reranking, generación con LLM.
- Cualquier dependencia de PDF u OCR (pymupdf, pytesseract, doctr) o torch
  con CUDA **en el entorno rcc del robot** (`conda.yaml`).

Ese es otro proyecto. Este robot debe seguir siendo ligero y rápido.

## Ingesta de documentos (en docker, no en el entorno rcc)
Decidido el 2026-11-03: `ingest_documentos.py` (documentos → descarga → OCR →
troceado → BGE-M3 → `documento_chunks`) se trajo de oceano-data a la raíz de
este repo, para tener toda la ingesta en un sitio. Corre SOLO en docker con
GPU: `docker/Dockerfile.ingesta` (deps congeladas en
`docker/requirements-ingesta.txt`, Python 3.14), servicio `ingesta` de
`docker-compose.yml` (`docker compose run --rm ingesta`).
- Sus dependencias no se añaden a `conda.yaml` ni a `requirements.txt`, y
  ninguna tarea del entorno rcc la importa (la tarea `ingesta_documentos` de
  `tareas.py` solo lanza `docker compose run --rm ingesta`, con las `DB_*`
  del Vault como variables de entorno).
- `.dockerignore` es una lista blanca: si la imagen necesita un archivo
  nuevo, añadirlo ahí y en el `COPY` del Dockerfile. Nunca abrirla a `*`
  (metería `.env` y `.venv` en el contexto de build).
- Usa dos conexiones de `keywords/db.py` (variables `DB_*`, ya no
  `OCEANO_DSN`): `conectar_transaccional()` para los chunks, sin autocommit y
  con commit/rollback por documento, y `conectar()` (autocommit) para el
  registro de errores. No pasar los chunks a la conexión en autocommit
  (chunks a medias = documento que se da por procesado).
- Al insertar cada fragmento le pone `bloque` (migración 011) solo por reglas
  (`keywords/bloques.py`, `bloque_origen='titulo'`) y solo si el título está
  dentro del fragmento; si no, NULL y lo clasifica después el LLM
  (`clasificarBloques.py`). `keywords/bloques.py` está en la lista blanca y en
  el `COPY` de la imagen.

## Clasificación de fragmentos por bloque (Ollama local)
`clasificarBloques.py` rellena `documento_chunks.bloque` (14 bloques de la
ficha, catálogo cerrado por CHECK). Corre en el entorno rcc, no en docker, y
necesita **Ollama encendido** en `OLLAMA_URL` (por defecto
`http://127.0.0.1:11434`) con el modelo `qwen3:4b-instruct-2507-q8_0`
(`BLOQUES_MODELO`). Si Ollama no responde: `[AVISO]` y código 0 (las reglas
sí se aplican; el LLM lo intenta al día siguiente).
- Pasadas: `reglas` (solo fragmentos con su título dentro), `llm` (el resto,
  con el título vigente heredado de los fragmentos anteriores) y `diaria`
  (las dos seguidas; es el paso 7/9 de `tareas.proceso_completo`). Lotes de 500
  por id con commit por lote: reanudable. `--ensayo CSV` no escribe en la
  base (sesión de solo lectura) y deja además 50 filas para leer a mano.
- `bloque_version` (`titulo-1`, `llm-<prompt>-<modelo>`): un fragmento con
  otra versión se vuelve a clasificar. Si cambian las reglas, el prompt o el
  modelo, subir la versión en `keywords/bloques.py`.
- Fallos por fragmento → `errores_procesamiento` con etapa `'bloque'`
  (migración 012) y `contexto.chunk_id`; tras 3 intentos pendientes se deja
  de reintentar. `Ejecucion.resolver_bloques()` los cierra.
- `tareas.py`: `LIMITE_BLOQUES` (tope por ejecución) y
  `BLOQUES_DESDE_ID=154940` (máximo id al aplicar 011). Los fragmentos
  anteriores se rellenan en pasadas aprobadas una a una; al acabar, poner
  `BLOQUES_DESDE_ID=0`.
- Va DESPUÉS del paso de docker: comparten la GPU.

## Título, resumen y objetivo de convocatorias (LLM de la estandarización)
`resumirConvocatorias.py` rellena `convocatorias.titulo` (≤ 90 caracteres),
`resumen` (2-3 frases, siempre en español) y `resumen_version` (migración
013) con el MISMO LLM que la estandarización: OpenRouter, `LLM_MODELO`,
`OPENROUTER_API_KEY` y `.env` (`resumen.cargar_config()` reutiliza
`llm_estandarizador.cargar_config()`; la petición es
`llm_estandarizador.peticion()`). Ya no usa Ollama local (decisión del usuario,
2026-11-17: dejar de ejecutar modelos en local). `LLM_PROVEEDOR=simulado` no
vale aquí (código 2): escribiría textos falsos que no se regeneran. Cada
ejecución tiene coste (el log da tokens y $; ~0,0012 $ por convocatoria con
`deepseek/deepseek-v4.1-flash`), también `--ensayo`. Es el paso 8/9 de
`tareas.proceso_completo`, después de `clasificarBloques` (usa sus bloques);
activado el 2026-11-17 con el visto bueno del usuario.
- Sin `max_tokens` en la petición: el modelo razona y el tope se gastaba en el
  razonamiento (respuesta sin contenido, `finish_reason='length'`).
- Objetivo (migraciones 015 y 016, misma llamada): siempre se pone.
  `objetivo_origen='bases'` si el modelo cita algún fragmento (numerados
  [F1]..., `resumen.seleccion()`; sus ids de `documento_chunks` van a la tabla
  `objetivo_fuentes` (migración 017, con FK a `documento_chunks` y `orden`;
  antes era un array en `convocatorias`: si se reprocesa un documento, sus
  citas se borran solas y la convocatoria vuelve a la pasada del objetivo);
  si no hay bases o no lo dicen, `'bdns'` (del título
  oficial y la finalidad, sin fuentes). Decisión del usuario 2026-11-17: antes
  quedaba NULL sin bases. Un `'bdns'` con fragmentos dados es incompleto
  (`resumen.objetivo_incompleto()`) y se registra error etapa `'objetivo'`.
  Pasada del objetivo (va ANTES que la de nuevas): rehace SOLO el objetivo de
  las ya resumidas sin objetivo, con `'bdns'` que ahora tienen fragmentos, o
  con `'bases'` que se quedaron sin citas en `objetivo_fuentes`; nunca cambia
  un `'bdns'` por otro, ni el título ni el resumen. Tope de 3 errores
  `'objetivo'` pendientes; `Ejecucion.resolver_objetivos()` los cierra.
  `--limite` cuenta las tres pasadas (cambios, objetivo y nuevas). El CSV de `--ensayo` trae
  `modo`, `objetivo_origen` y `texto_citado` para revisar las citas.
- Plazo en la entrada: una fecha con origen `calculada` no se pasa como
  fecha, sino el texto original del plazo (el modelo la escribiría como exacta).
- Entrada: metadatos de BDNS (título oficial, órgano, presupuesto, plazo,
  finalidad, nombres de beneficiarios/sectores/regiones/instrumentos) y el
  comienzo de los fragmentos de los bloques `objeto`, `beneficiarios` y
  `cuantia`; sin fragmentos, solo metadatos.
- Solo convocatorias NUEVAS: `--desde AAAA-MM-DD` es obligatoria y compara
  con `created_at`. En el `.bat`, `RESUMEN_DESDE` es el día anterior al
  despliegue y no se cambia nunca. Las anteriores no se resumen (no hay
  relleno, a propósito).
- Huella de los datos clave (migración 017): `resumen_huella` es el md5 de
  presupuesto, descripción, fechas y textos del plazo y beneficiarios, tal y
  como estaban al resumir. La expresión `resumen.SQL_HUELLA` vive SOLO en
  `keywords/resumen.py` (la usan las consultas de `resumirConvocatorias.py` y
  `Ejecucion.resolver_resumenes()`, que la recibe como argumento). Orden de
  la ejecución: siembra (pone la huella a las resumidas que no la tienen, sin
  LLM y sin coste; no en `--ensayo`), pasada de **cambios** (rehace título,
  resumen y objetivo de las resumidas cuya huella ya no coincide: la revisión
  en BDNS les cambió un dato clave; etapa `'resumen'`, mismo tope de 3),
  objetivo y nuevas. Fuera de esos datos no se regenera nada, tampoco porque
  cambie el prompt o el modelo; `resumen_version` solo sirve para saber con
  qué se generó. El UPDATE de nuevas exige `titulo IS NULL` y el de cambios
  `titulo IS NOT NULL`.
- Espera a los documentos: una convocatoria `Abierta` se resume cuando todos
  sus documentos tienen fragmentos (o un error `documento`) y ningún
  fragmento suyo está sin bloque, o pasados `resumen.ESPERA_DIAS` (2) desde
  que entró. Las demás no esperan (la ingesta no procesa sus documentos).
- OpenRouter sin responder (red, 429, 5xx tras reintentar) → `[AVISO]` y
  código 0, sin registrar nada. Clave rechazada o sin crédito (401/402/403) →
  `[ERROR]` y código 1 (para el `.bat`). Fallos por convocatoria →
  `errores_procesamiento` con etapa `'resumen'`; tras 3 pendientes se deja de
  intentar. `Ejecucion.resolver_resumenes()` los cierra. No es etapa
  reprocesable (`reprocesarErrores.py` no la toca).
- `--ensayo CSV` (solo lectura) para revisar el prompt antes de cambiarlo.
  Si cambia el prompt o `entrada()`, subir `VERSION_PROMPT` en
  `keywords/resumen.py`.

## Sugerencia de procedimiento (Jev, catálogo de la plataforma) — RETIRADA
**Retirada el 2026-12-14 (decisión del usuario): la plataforma IDR asigna el
procedimiento al hacer el matching.** El código se conserva sin borrar, pero no
se ejecuta: su paso y su tarea están comentados en `tareas.py` y `robot.yaml`. La tabla
`convocatoria_procedimiento` la quita la migración 019 (para reactivar el
código habría que volver a aplicar la 018; el valor `'procedimiento'` sigue
permitido en la etapa de `errores_procesamiento`). No volver a
activarla ni añadir aquí nada de asignación de procedimientos sin decidirlo
antes. Lo que sigue describe cómo funcionaba.

`sugerirProcedimiento.py` guarda en `convocatoria_procedimiento` (migración
018, una fila por convocatoria) el % de encaje de cada convocatoria NO cerrada
con los procedimientos de la plataforma IDR. Hoy el consultor los fija a mano en
`convocatoria_plataforma.procedimiento_id`; la plataforma lee esta base y podrá
sugerirlo. Decisiones del usuario (2026-12-09): LLM y no reglas, porque IDR va a
enriquecer el detalle de los procedimientos, y catálogo leído de la plataforma
(no copiado aquí).
- Catálogo: base de la plataforma (`PLATAFORMA_DB_*`,
  `db.conectar_plataforma()`, sesión de SOLO LECTURA; el robot nunca escribe
  allí). Procedimientos de `subvenciones` no archivados con sus fases
  (`procedimientos.SQL_CATALOGO`); los de `fiscalidad` no tienen convocatoria.
  El detalle de cada opción lo pone la plataforma: no meter en el código
  nombres de procedimientos, órganos ni palabras clave.
- Modelo: `typesafe/jev-1.13` (constante `procedimientos.MODELO`). NO es de
  chat: Decisions API de OpenRouter (`POST /api/alpha/decisions`,
  `llm_estandarizador.decision()`, misma `OPENROUTER_API_KEY`), una pregunta
  `choice` con los uuid de los procedimientos como claves. Devuelve
  `probabilities` (suman 1: encaje relativo) y `confidence`, que no se usa: la
  confianza guardada es la probabilidad del elegido. ~0,00004-0,0002 $ por
  convocatoria.
- Entrada (`procedimientos.estado()`): `resumen.datos_bdns()` (sin el estado de
  vigencia), título/resumen/objetivo del resumen y los fragmentos de
  `resumen.seleccion()`. La consulta de fragmentos y el reparto en hilos se
  importan de `resumirConvocatorias.py`.
- Huella (`procedimientos.huella()`): sha256 de todo lo que ve el modelo. Las no
  cerradas se reclasifican solas si cambia la convocatoria, su resumen, sus
  fragmentos, el catálogo, las instrucciones, el modelo o `VERSION`. Si cambian
  `INSTRUCCIONES`, `criterios()` o `estado()`, subir `VERSION`. Las cerradas
  conservan su última sugerencia. Pasadas `nuevas` y `cambios`; `--limite`
  cuenta las dos; `--codigo` fuerza una (también cerrada).
- Fallos: plataforma sin conexión o < 2 procedimientos → `[AVISO]` y código 0;
  falta configuración (`PLATAFORMA_DB_NAME`, clave, `LLM_PROVEEDOR=simulado`) →
  código 2; OpenRouter igual que el resumen (aviso 0, clave/crédito 1); otro
  error de PostgreSQL al leer el catálogo (permisos) → código 1. Fallo de una
  convocatoria (respuesta no válida, `refusal`) → etapa `'procedimiento'`,
  tope de 3 pendientes; `Ejecucion.resolver_procedimientos()` cierra los que
  tienen sugerencia guardada DESPUÉS del error. No reprocesable.
- `--ensayo CSV`: base de ingesta en solo lectura, una columna por
  procedimiento; llama a Jev (coste mínimo).
- Era el paso 9/10 del proceso diario (`LIMITE_PROCEDIMIENTOS`, 2000), después
  del resumen (hoy comentado en `tareas.py`); activado el 2026-12-09, tras la primera pasada (1.471
  convocatorias, 0,22 $, sin errores). La base de la plataforma está en un
  servidor remoto que a veces corta la conexión: ese día el paso avisa y no
  clasifica nada.

## Stack
- Robocorp: Python 3.10 en entorno rcc (`conda.yaml`; `requirements.txt` lleva
  las mismas versiones para entornos fuera de rcc: si cambia una, cambiar la
  otra). SO: Windows. Las tareas están en `robot.yaml` y `tareas.py`; la
  programación horaria es de Control Room.
- Este repositorio es la versión Robocorp del robot Python
  (`../obtencion_convocatorias_python`): mismos scripts y mismo historial de
  git; solo cambian `robot.yaml`, `conda.yaml` y `tareas.py` (y que no tiene
  `ejecutar_ingesta.bat`). Los scripts se mantienen idénticos en los dos: no
  meter `robocorp` en ellos.
- Secretos: secreto `oceano_azul` del Vault, con las claves de `.env.example`.
  `tareas.py` las pasa a cada script como variables de entorno, que mandan
  sobre `.env` (opcional, solo desarrollo local y scripts fuera de rcc).
- PostgreSQL con `vector` (pgvector) y `uuid-ossp`.
- psycopg2, pandas, sentence-transformers, python-dotenv.
- API BDNS: https://www.infosubvenciones.es/bdnstrans/api

## Mapa del código
- `convocatorias.py`, `convRecientes.py`, `convocatoriasFecha.py`,
  `updateConvoca.py`, `updateInfo.py`, `resolverHistorial.py`,
  `reprocesarErrores.py` — las 7 tareas (scripts con
  `if __name__ == '__main__'`).
- `convRecientes.py` — rango desde la última `fecha_recepcion` guardada
  (solo hasta hoy: hay filas de prueba con fechas futuras) menos
  `MARGEN_DIAS` (2), mínimo desde ayer, tope `MAX_DIAS` (60) con aviso;
  `--desde dd/mm/aaaa` lo fuerza. Si el robot no corre unos días, la siguiente
  ejecución los recoge; repetir días solo cuesta el listado (modo
  `Recientes`).
- `keywords/db.py` — conexión PostgreSQL (psycopg2, autocommit, filas
  `DictRow` accesibles por índice y por nombre). Sustituye a `RPA.Database`
  con la misma semántica; carga `.env`. `conectar_plataforma()`: la base de la
  plataforma IDR (`PLATAFORMA_DB_*`), en sesión de solo lectura (retirada:
  solo la usaba `sugerirProcedimiento.py`).
- `keywords/listar_convocatorias.py` — cliente de la API del BDNS.
- `updateInfo.py` — revisión en BDNS de las ya guardadas, por cadencia según
  `estado_vigencia` y `revisada_at` (migración 017; `datBBDD._SQL_GRUPO`):
  grupo 1 a diario (`Abierta`, `Pendiente`); grupo 2 cada 7 días
  (`Indefinida`, `SinDatos`, y `Cerrada` con fin en los últimos 90 días y
  `fecha_fin_origen` `calculada`/`texto`: el fin lo calculó el robot y BDNS
  puede publicar después el real); grupo 3 cada 30 días (el resto de
  `Cerrada`). Las nunca revisadas tocan siempre; por días, no por horas.
  Prioridad con el tope: grupo y revisión más antigua. Solo códigos
  numéricos (las filas manuales y de pruebas `M0000xx` no existen en BDNS:
  un 204 las cerraría). `--limite` (2000), `--codigo` (toque o no),
  `--dry-run` (solo SELECT). Modo `UPDATE` de `procesar_convocatorias`, 0,5 s
  entre peticiones; marca `Cerrada` solo con `no_existe`/`no_canonica`.
- `keywords/datBBDD.py` — carga por lotes. `procesar_convocatorias()` es el
  punto central: parte en lotes de 50 (`procesar_lote()`), descarga de una en
  una y guarda por fases (atajo «sin cambios» → UPSERT → documentos →
  anuncios → `scorer.guardar_lote()` → `embedder.guardar_lote()` → cierre de
  errores → anotación), una sentencia por fase y lote
  (`Database.ejecutar_lote`). No romper ese orden.
  Huella (migración 017): `bdns_hash` = sha256 del detalle de BDNS sin
  `advertencia` (`huella_bdns()`). Si la guardada coincide con la
  descargada, la convocatoria no pasa por ninguna fase (ni scoring nuevo, ni
  V9, ni embedding) y cuenta como `ok` (`[lote] sin cambios: N de M`). El
  UPSERT la vacía y la anotación final (`_anotar()`, una sentencia por lote)
  la escribe solo si la convocatoria acabó completa (UPSERT, anuncios,
  scoring y embedding); también pone `revisada_at` a todo lo pedido a BDNS,
  con cualquier resultado. Para forzar que una convocatoria se reprocese
  entera: `UPDATE convocatorias SET bdns_hash = NULL WHERE codigo_bdns =
  '...'` (lo ejecuta el usuario).
  Anuncios (tabla `anuncios`, PK `(convocatoria_id, num_anuncio)`, FTS en
  español): los publicados en diarios oficiales que trae el detalle. Se
  guardan los que lista BDNS y se borran los que ya no (como los
  documentos), con el HTML original (`texto_html`) y en texto plano
  (`html_a_texto()`, `html.parser` de la biblioteca estándar). Un fallo es
  etapa `anuncio` (reprocesable): no impide scoring ni embedding, pero la
  convocatoria queda en `error` y sin huella. Si una fase falla,
  `_fase` la repite convocatoria a convocatoria. `consultar_convotaria()` es
  un lote de 1.
  Caché por ejecución (`_Cache`, a nivel de módulo): órganos, `catalogo_items`
  y configuración activa de scoring se cargan al primer uso con 3 sentencias;
  `buscar_organo_id()` y `buscar_o_insertar_catalogo()` solo van a la base de
  datos para lo que no está en ella. `reiniciar_cache()` la vacía.
- `keywords/scorer.py` — scoring V1–V9 (reglas + keywords + campos
  estructurados). 100% offline a propósito: no importa `requests`. V9 se
  guarda provisional (=1) en la ingesta; `historial.py`/`resolverHistorial.py`
  lo resuelven después. Ver "V9 desacoplado de la ingesta" más abajo.
- `keywords/historial.py` — la única parte del motor de scoring que depende
  de red (llamadas a BDNS para V9). Solo la llama `resolverHistorial.py`,
  nunca la ingesta.
- `keywords/embedder.py` — embedding BGE-M3 de descripción + bases reguladoras.
- `keywords/registro_errores.py` — `Ejecucion(db, tarea)`: único escritor de
  `errores_procesamiento` (migración 010). Registrar nunca lanza. `scorer` y
  `embedder` propagan sus excepciones: las registra `datBBDD._fase`.
- `reprocesarErrores.py` — vuelve a pedir a BDNS las convocatorias con errores
  pendientes (`--codigo`, `--limite`, `--max-intentos`, `--dry-run`) por el
  mismo camino que la carga (`procesar_convocatorias`).
- `keywords/resolucion_fechas.py` — parseo de fechas en texto libre (es/ca/gl) y
  cálculo de `estadoVigencia`. Sin dependencias de BD: testeable
  en aislado. `datBBDD.py` y `updateConvoca.py` solo llaman a
  `resolver_fechas()`/`format_fecha()`. Duraciones en cifras, en letra y
  mixtas («Quince (15) días») y ordinales («décimo día hábil») con una sola
  gramática (`_duracion`), contadas desde la base que diga su referencia
  (`_referencia`: publicación → recepción; inicio; nada → inicio o
  recepción; otro hecho → sin fecha). Tests: `tests/test_resolucion_fechas.py`.
  **La fecha de BDNS manda:** si BDNS da inicio y fin se usan esas; solo se
  calcula la que deja vacía. Devuelve el origen de cada fecha
  (`inicioOrigen`/`finOrigen`: `bdns`, `texto` o `calculada`), que el UPSERT
  guarda en `fecha_inicio_origen`/`fecha_fin_origen` (migración 014) para que
  el usuario final distinga una fecha de BDNS de una calculada.
- `resolverHistorial.py` — tarea aparte (su propio horario en el scheduler)
  que resuelve `scoring_results.v9_estado='pendiente'/'error'` por lotes,
  con caché (`historial_cache`) y throttling. Nunca se llama desde la
  ingesta principal.
- `ingest_documentos.py` — ingesta de documentos → `documento_chunks` (en
  docker, ver "Ingesta de documentos").
- `keywords/bloques.py` — detector de títulos, reglas título → bloque y
  clasificación con Ollama (prompt, esquema y versiones). Lo usan
  `ingest_documentos.py` y `clasificarBloques.py`: el prompt y el catálogo
  viven solo aquí.
- `clasificarBloques.py` — clasificación de fragmentos por bloque (ver
  "Clasificación de fragmentos por bloque").
- `keywords/resumen.py` — prompt, esquema, versión, armado de la entrada y
  llamada al LLM del título, resumen y objetivo (OpenRouter vía
  `keywords/llm_estandarizador.py`; no usa Ollama).
- `keywords/llm_estandarizador.py` — cliente OpenRouter del robot
  (`cargar_config()`, `peticion()` de chat y `decision()` de la Decisions
  API, retirada con la sugerencia de procedimiento), compartido por la
  estandarización y el resumen.
- `resumirConvocatorias.py` — título y resumen de las convocatorias nuevas
  (ver "Título y resumen de convocatorias").
- `keywords/procedimientos.py` — modelo, versión, instrucciones, catálogo,
  entrada, huella y validación de la sugerencia de procedimiento (RETIRADO:
  no se ejecuta).
- `sugerirProcedimiento.py` — % de encaje con los procedimientos de la
  plataforma (RETIRADO: ver "Sugerencia de procedimiento").
- `tareas.py` — tareas de `robot.yaml`: una por script, `tests` y
  `proceso_completo` (9 pasos, en orden):
  convRecientes, reprocesarErrores, updateInfo, updateConvoca,
  resolverHistorial, ingesta docker, clasificarBloques, resumirConvocatorias,
  estandarización (el de sugerirProcedimiento está comentado). `reprocesarErrores` y `updateInfo` van justo después de la
  carga para que lo reprocesado y lo revisado pase por los pasos siguientes
  (`LIMITE_REPROCESO`, 200; `LIMITE_REVISION`, 2000); `updateInfo` antes de
  `updateConvoca` para que las fechas nuevas entren en el recálculo de
  vigencia. Cada paso es un proceso aparte con `sys.executable`; un código
  distinto de 0 hace fallar la tarea y para el proceso. Los límites por
  ejecución son constantes de `tareas.py`.
- `backup_oceano_azul.bat` — `pg_dump -Fc` de la base de `.env` con el
  contenedor docker `mi-postgres` (lo verifica con `pg_restore -l`), en
  `backups/` (ignorado por git).
- `variables/variables_.py` — catálogos.
- `scripts/backfill_embeddings.py` — backfill masivo. Se ejecuta FUERA del
  entorno del robot (necesita torch con CUDA).
- `scripts/backfill_id_bdns_nivel3.py` — backfill de `organos.id_bdns_nivel3`
  para órganos creados antes de la migración 008. Se ejecuta fuera del robot
  (psycopg2 directo). Idempotente (`WHERE id_bdns_nivel3 IS NULL`).
- `scripts/recalcular_plazos.py` — de una vez, sin pedir nada a BDNS: pone el
  origen de las fechas ya guardadas (coincide con lo que el analizador
  anterior, `ee31e90` vía `git show`, o el actual sacan de los textos →
  `calculada`/`texto`; si no → `bdns`) y recalcula las fechas de plazo que el
  analizador antiguo estimó mal (fin NULL, o fin = recepción + 1 con una
  duración en `text_fin`, nunca si ese fin es `bdns`). Toca solo las dos
  fechas, sus orígenes y `estado_vigencia`. Ensayo por defecto (solo
  lectura, `--csv` obligatorio); escribe solo con `--aplicar`, y su CSV
  guarda los valores anteriores para deshacer. Corre en el entorno rcc.

## V9 desacoplado de la ingesta (historial de recurrencia)
`buscar_historial_previo()` hace 1-3 llamadas HTTP a BDNS por convocatoria.
Antes vivía dentro de `scorer.calcular_y_guardar()`, en la ruta caliente de
la ingesta (`databaseInsert()`, hoy `procesar_convocatorias()`) — con `pageSize=10000` en "Traer todas las convocatorias"
eso multiplicaba el tiempo de ingesta y arriesgaba que BDNS bloqueara la IP.

Dos IDs de órgano distintos, no confundir:
- `organos.id` — SERIAL propio, interno. Es el FK de `convocatorias.organo_id`.
- `organos.id_bdns_nivel3` — el ID numérico que BDNS usa internamente para
  ese mismo organismo en su propio catálogo (`/organos`). Sin relación
  aritmética con `organos.id`. Es el único que entiende el parámetro
  `?organos=X` de `/convocatorias/busqueda`, que es lo que necesita V9.

`id_bdns_nivel3` se resuelve por texto (comparando `nivel3` contra el
catálogo `df_organos` cacheado — `datBBDD.get_id_organo_bdns()`) **una sola
vez por órgano, dentro de `datBBDD.buscar_organo_id()`**, y se persiste. No
se recalcula por convocatoria ni se vuelve a resolver en
`resolverHistorial.py`: ese script solo hace un JOIN para leerlo. Repetir la
resolución por texto en un segundo sitio reintroduciría el mismo punto
frágil (mayúsculas/tildes/espacios distintos entre el endpoint de
convocatorias y el de organismos de BDNS pueden hacer fallar el match en
silencio) dos veces en vez de una.

Flujo completo:
1. La ingesta (`datBBDD.buscar_organo_id`) resuelve y guarda
   `organos.id_bdns_nivel3` la primera vez que ve un órgano (y, si quedó NULL
   en un intento anterior, lo reintenta una sola vez por ejecución).
2. `scorer.calcular_y_guardar()` calcula V1-V8 sin red, guarda V9=1
   (conservador) y `v9_estado='pendiente'` — siempre, sin mirar el órgano.
3. `resolverHistorial.py`, en su propio horario:
   a. Pasa a `v9_estado='sin_organo'`, sin tocar BDNS, las filas cuyo
      `organos.id_bdns_nivel3` sigue NULL (órgano sin resolver).
   b. Para el resto, resuelve el historial (con caché en `historial_cache`
      por `organo_id` + título normalizado sin año —
      `historial.normalizar_titulo()`— y throttling de 0.5s entre llamadas
      reales a BDNS) y completa la MISMA fila de `scoring_results` (no crea
      una versión nueva) vía `scorer.recalcular_con_historial()`, que
      reutiliza `pesos_snapshot` de la fila (no la config activa actual) y
      los v1-v8 ya guardados.

Trampa a no repetir: si se añade otro sitio que llame a
`historial.buscar_historial_previo()` o a `datBBDD.get_id_organo_bdns()`
directamente desde la ingesta o desde el resolver (en vez de leer
`organos.id_bdns_nivel3` ya persistido), se reintroduce el cuello de botella
y la fragilidad de matching que esto resolvió.

## Convenciones
- Migraciones en `migrations/NNN_descripcion.sql`: numeradas, con cabecera de
  comentario, `BEGIN;`…`COMMIT;` y un `DO $$` de verificación al final.
- `schema_init.sql` refleja el estado FINAL del esquema (ya incluye 003, 006,
  007, 008, 009, 010, 011, 012, 013, 014, 015, 016, 017, 018 y 019, y la DDL completa de `documento_chunks`). Si se
  añade una migración, actualizar también `schema_init.sql`.
- El texto está en español; el FTS usa la configuración `spanish`.
- Embeddings siempre normalizados (`normalize_embeddings=True`) y con
  `vector_cosine_ops`, para casar con el índice HNSW.
- `embedder._texto_para_embedder()` y `scripts/backfill_embeddings.py` deben
  construir el MISMO texto. Si cambia uno, cambia el otro o se mezclan
  embeddings de dos criterios distintos.

## Trampas conocidas (no repetir)
- La conexión va en autocommit a propósito (igual que `RPA.Database`): un
  error en scoring/embedding no debe deshacer el UPSERT ni dejar la conexión
  en estado abortado para las convocatorias siguientes.
- `datBBDD._guardar_documentos` usa `ON CONFLICT (convocatoria_id, url)`: depende del
  índice único `idx_docs_conv_url` (migración 006). No volver al DELETE+INSERT:
  churnea los ids de documentos innecesariamente.
- `embedder` carga el modelo con singleton perezoso. No cargarlo por fila.
- La caché de `datBBDD` vive lo que el proceso. En tests, llamar a
  `datBBDD.reiniciar_cache()` en `setUp`: si no, un test ve los órganos y
  catálogos que cargó otro con su propia base de datos falsa.
- La configuración de scoring se lee una vez por ejecución, a propósito: si un
  administrador la cambia a mitad de una carga, esa carga sigue con la
  anterior (todas sus convocatorias comparten `pesos_snapshot`). No volver a
  leerla por convocatoria.
- No copiar el prompt, el esquema JSON ni el catálogo de bloques fuera de
  `keywords/bloques.py`: la ingesta, la tarea diaria y el relleno deben
  clasificar igual y compartir `bloque_version`.
- No añadir `titulo`, `resumen`, `resumen_version`, `resumen_huella`,
  `objetivo` ni `objetivo_origen` al INSERT/UPSERT de `datBBDD.py`: la
  ingesta reescribiría a diario lo que generó el LLM. `objetivo_fuentes` ya no
  es una columna: es una tabla que solo escribe `resumirConvocatorias.py`. El
  prompt del resumen y la expresión `SQL_HUELLA` viven solo en
  `keywords/resumen.py`.
- No escribir `bdns_hash` en el UPSERT ni antes de que acaben todas las
  fases: el UPSERT la pone a NULL y solo `_anotar()` la escribe, para las
  completas. Con la huella escrita antes, un fallo de anuncios, scoring o
  embedding dejaría la convocatoria «sin cambios» para siempre y nunca se
  rehará. `revisada_at` sí se anota siempre (los fallos los reintenta
  `reprocesarErrores.py`, no la cadencia).
- Los fragmentos anteriores al arreglo de `trocear()` tienen desfase: su
  `seccion` suele ser el título que abre el fragmento SIGUIENTE. Por eso las
  reglas exigen el título dentro del texto.
- Plazos en texto (`resolucion_fechas.py`): no añadir otra regex de duración;
  se extienden las tablas de `_duracion` (antes había cuatro regex con huecos
  distintos y 2.161 convocatorias quedaron cerradas o sin datos por error).
  La regla «día siguiente» solo vale para textos SIN duración: como último
  recurso convertía cualquier plazo no entendido en fin = recepción + 1. En
  `text_inicio` una duración solo cuenta si es una espera («transcurridos 5
  días…»); si no, es la longitud del plazo y no se usa para el inicio.

## Reglas para Claude Code
- Preguntar antes de modificar el esquema de la BD.
- **Nunca ejecutar SQL que cambie la base: lo ejecuta siempre el usuario.**
  Esto incluye:
  - migraciones y cualquier script `.sql` (`psql -f`…);
  - `INSERT`, `UPDATE`, `DELETE` y DDL sueltos;
  - los scripts que escriben en la base (`--aplicar` y similares).

  Claude prepara el archivo o el comando, explica qué hace y se lo da al
  usuario para que lo lance él. Las consultas de solo lectura (`SELECT`, ensayos
  en sesión de solo lectura) sí puede ejecutarlas.
- Trabajar en rama de git; mostrar el diff y esperar aprobación.
- Nunca commitear credenciales ni el DSN: van en el Vault, en `.env` (ignorado por git) o por variable de entorno.
- Antes de una migración o un backfill: recordar `pg_dump`.
