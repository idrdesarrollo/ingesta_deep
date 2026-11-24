# Tasks

## 1. Esquema

- [x] 1.1 Crear `migrations/013_convocatorias_resumen.sql` con:
  - cabecera (motivo, ejecutar, `pg_dump` antes, vuelta atrás y nota sobre `updated_at`) y `BEGIN`/`COMMIT`;
  - `ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS` de `titulo`, `resumen` y `resumen_version` (TEXT, admiten NULL);
  - el CHECK `chk_conv_resumen` (las tres vacías o las tres rellenas, borrándolo antes con `DROP … IF EXISTS`);
  - el CHECK de `errores_procesamiento.etapa` con `'resumen'`;
  - un `DO $$` que verifique las 3 columnas, el CHECK y la etapa.

  Actualizar igual `schema_init.sql`: columnas en `convocatorias`, CHECK y comentario `-- 'resumen': migrations/013`.

  Verificar en una base desechable (`createdb` temporal + `schema_init.sql`):
  - la migración se ejecuta dos veces sin error e imprime OK;
  - un UPDATE con solo `titulo` relleno falla por el CHECK;
  - un INSERT en `errores_procesamiento` con etapa `resumen` entra.
- [x] 1.2 Con aprobación explícita del usuario y tras `pg_dump`, aplicar la 013 a la base local. Verificar con `\d convocatorias` y con `SELECT count(*) FROM convocatorias WHERE titulo IS NOT NULL` = 0.

- [x] 1.3 Crear `migrations/015_convocatorias_objetivo.sql` (cabecera, `BEGIN`/`COMMIT`, `objetivo TEXT`, `objetivo_fuentes BIGINT[]`, `chk_conv_objetivo` y `DO $$` de verificación) y actualizar igual `schema_init.sql`.
- [x] 1.4 (usuario) Tras `pg_dump`, aplicar la 015. Verificar con `\d convocatorias` que están las dos columnas y el CHECK.

## 2. Módulo `keywords/resumen.py`

- [x] 2.1 Crear `keywords/resumen.py` con:
  - `INSTRUCCIONES`: título ≤ 90 caracteres sin fórmulas administrativas; resumen de 2–3 frases en lenguaje llano; siempre en español; prohibido mencionar datos que no estén en la entrada; JSON `{"titulo", "resumen"}`;
  - `ESQUEMA_LLM`, `VERSION_PROMPT = "1"`, `MODELO_LLM` (env `RESUMEN_MODELO`, por defecto `bloques.MODELO_LLM`) y `version()`;
  - `MAX_TEXTO_BLOQUE`, `BLOQUES_ENTRADA = ('objeto', 'beneficiarios', 'cuantia')` y `ESPERA_DIAS = 2`;
  - `entrada(meta, fragmentos)`, `normalizar(salida)` y `resumir_llm(meta, fragmentos, modelo=None, url=None)`. Esta última importa `OLLAMA_URL`, `OllamaNoDisponible` y `comprobar_ollama` de `keywords/bloques.py`, lanza `OllamaNoDisponible` ante un `ConnectionError` y propaga cualquier otro fallo.

  Verificar con `tests/test_resumen.py`, sin Ollama:
  - `entrada` incluye los metadatos que no son NULL y omite los NULL;
  - corta cada bloque a `MAX_TEXTO_BLOQUE`, ignora bloques fuera de `BLOQUES_ENTRADA` y funciona sin fragmentos;
  - `normalizar` recorta un título de 120 caracteres a ≤ 90 sin partir una palabra y colapsa espacios;
  - `normalizar` lanza `ValueError` con un título o un resumen vacíos;
  - `resumir_llm` con `requests.post` simulado envía `format`, `temperature 0` y `think False`, y traduce `ConnectionError` a `OllamaNoDisponible`;
  - `version()` cambia al cambiar el modelo.
- [x] 2.3 Objetivo con citas (design.md §10): `seleccion()` numera los fragmentos `[F1]`…; el esquema y el prompt piden `objetivo` y `objetivo_citas`; `normalizar(salida, ids)` devuelve `(titulo, resumen, objetivo, objetivo_fuentes)` y deja el objetivo en NULL sin cita válida; `VERSION_PROMPT = "3"`. En la tarea: los fragmentos llevan su id, el UPDATE escribe `objetivo` y `objetivo_fuentes`, y el CSV de ensayo trae `objetivo`, `objetivo_fuentes` y `texto_citado`. Verificado con `tests/test_resumen.py` y `tests/test_resumir_convocatorias.py` en verde.
- [x] 2.4 Pasar del Ollama local al LLM de la estandarización (design.md §11): `llm_estandarizador.peticion()` compartida, `resumen.cargar_config()`, `ServicioNoDisponible` / `AccesoDenegado`, sin `max_tokens`, `MAX_TEXTO_BLOQUE = 4000`, `VERSION_PROMPT = "5"`, coste en el log, código 2 con configuración no válida o `simulado`. Verificado con la suite en verde y el ensayo real del 2026-11-17 (`output/resumen_ensayo_openrouter.csv`: 33/33, 16 con objetivo, 0,041 $).
- [x] 2.5 Objetivo siempre con su origen (design.md §12): migración 016 (`objetivo_origen`, `chk_conv_objetivo` nuevo, etapa `objetivo`) y `schema_init.sql`; prompt v6; `_objetivo()` con origen y `objetivo_incompleto()`; pasada del objetivo antes de la de nuevas (`PENDIENTE["objetivo"]`, `SQL_OBJETIVO`); errores `objetivo` y `Ejecucion.resolver_objetivos()`. Verificado con la suite en verde.
- [x] 2.6 (usuario) Tras `pg_dump`, aplicar la 016. Verificar con `\d convocatorias` la columna y el CHECK.
- [x] 2.2 Ensayo del prompt contra el modelo real con 50–100 convocatorias (`--ensayo`, ver 3.3) y lectura a mano con el usuario: que no se invente datos, que el título sea ≤ 90 y no administrativo, que las convocatorias en catalán o gallego salgan en español, y que el objetivo diga la finalidad y sus citas (`texto_citado`) la justifiquen. Ajustar `INSTRUCCIONES`, y subir `VERSION_PROMPT` si cambian, hasta tener el visto bueno. Verificar con el CSV revisado y aprobado.

## 3. Tarea `resumirConvocatorias.py`

- [x] 3.1 Crear `resumirConvocatorias.py`:
  - argumentos `--desde` (obligatoria, AAAA-MM-DD), `--limite`, `--lote` (50), `--hilos` (8), `--codigo` y `--ensayo CSV`;
  - consulta de pendientes y listas: `titulo IS NULL`, `created_at >= desde`, regla de espera de design.md §4 y exclusión por `SQL_EXCLUIDOS` (≥ 3 errores `resumen` pendientes), recorrida por `id` en lotes;
  - consulta por lote de metadatos (con nombres de órgano y catálogos) y de fragmentos de los 3 bloques;
  - resumen en paralelo y `UPDATE … WHERE c.titulo IS NULL` con commit por lote;
  - registro de fallos con etapa `resumen`;
  - `[AVISO]` y código 0 si Ollama no está o cae;
  - log por lote;
  - `ejecutar(conn, ejecucion, args, resumir=…, comprobar=…)` inyectable;
  - `main()` con dos conexiones (transaccional + autocommit para `Ejecucion`) y solo lectura en el ensayo.
- [x] 3.2 Añadir `Ejecucion.resolver_resumenes()` en `keywords/registro_errores.py` (pendientes `resumen` cuya convocatoria tiene `titulo` → `resuelto`) y llamarlo al final de `main()` cuando no es ensayo. Verificar con un caso nuevo en `tests/test_registro_errores.py`: el SQL filtra `etapa = 'resumen'` y que la convocatoria tenga `titulo`.
- [x] 3.3 Verificar con `tests/test_resumir_convocatorias.py`, con conexión, selector y LLM falsos como en `tests/test_clasificar_bloques.py`:
  - sin `--desde`, `SystemExit` antes de conectar;
  - un UPDATE y un commit por lote, con la guarda `titulo IS NULL` en el SQL;
  - el fallo de una convocatoria registra `resumen` con `convocatoria_id`, `codigo_bdns` y `contexto` (modelo y versión), y las demás se guardan;
  - si Ollama no responde: aviso, código 0, sin escrituras ni errores registrados;
  - si Ollama cae a mitad: se guarda lo ya hecho y para con código 0;
  - el ensayo escribe el CSV y no hace commits ni registra errores;
  - `--limite` se respeta;
  - el SQL de pendientes contiene el corte por `created_at`, `estado_vigencia <> 'Abierta'`, el plazo de `ESPERA_DIAS` y la exclusión por intentos.

  Ejecutar `python -m unittest discover tests` en verde.
- [x] 3.4 Prueba en la base local (tras 1.2 y 2.2), con aprobación del usuario: `python resumirConvocatorias.py --desde <ayer> --limite 20`. Verificar:
  - que las convocatorias resumidas tienen las 3 columnas, y `objetivo` con `objetivo_fuentes` las que tienen bases;
  - que una segunda ejecución no vuelve a enviar esas convocatorias al modelo;
  - que una convocatoria con `created_at` anterior al corte sigue con `titulo` NULL;
  - que, después de `convRecientes.py`, una convocatoria resumida conserva su `titulo`.

## 4. Proceso diario y documentación

- [x] 4.1 `ejecutar_ingesta.bat` (paso 6 activado el 2026-11-17 por petición del usuario; falta la ejecución completa):
  - paso `6/7 resumirConvocatorias` tras `clasificarBloques` con `--desde %RESUMEN_DESDE% --limite %LIMITE_RESUMEN%`;
  - la estandarización pasa a `7/7`;
  - variables `RESUMEN_DESDE` (día del despliegue − 1) y `LIMITE_RESUMEN=1000`, comentadas;
  - cabecera con el orden actualizado.

  Verificar ejecutando `ejecutar_ingesta.bat` (con aprobación del usuario) y comprobando en la salida que el paso 6/7 va entre `clasificarBloques` y la estandarización.
- [x] 4.2 `CLAUDE.md`:
  - sección "Título y resumen de convocatorias (Ollama local)": qué hace, `--desde` obligatoria, nunca sobrescribe, espera de 2 días, Ollama apagado → código 0, etapa `resumen` y la versión;
  - entradas en "Mapa del código" para `resumirConvocatorias.py` y `keywords/resumen.py`;
  - `schema_init.sql` incluye la 013;
  - trampa a no repetir: no añadir `titulo` ni `resumen` al UPSERT de `datBBDD.py`, y no copiar el prompt fuera de `keywords/resumen.py`.

  Verificar releyendo que los comandos documentados coinciden con los argumentos de la tarea.
