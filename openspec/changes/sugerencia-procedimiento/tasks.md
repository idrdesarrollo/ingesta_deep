# Tasks

## 1. Confirmar la forma de la respuesta de Jev 1.13

- [x] 1.1 Con un script de usar y tirar en el scratchpad (no en el repo), mandar a `POST https://openrouter.ai/api/alpha/decisions` 2–3 convocatorias reales: una del CDTI, una corriente y una en catalán. Usar una pregunta `choice` cuyas `criteria` tengan como claves los uuid de los 6 procedimientos de `subvenciones`.
  - Anotar en `design.md` (§1 y §8) la forma real de `answers` (`type`, `choice`, `probabilities`, `confidence`, `refusal`) y de `usage` (`input_tokens`, `cost`), y si acepta uuid como clave y `state` como objeto.
  - Si algo no coincide con el diseño, parar y revisar el diseño con el usuario antes del grupo 2.
  - Verificar: la respuesta anotada en `design.md` y el coste real por convocatoria.

## 2. Esquema

- [x] 2.1 Crear `migrations/018_convocatoria_procedimiento.sql`:
  - cabecera (motivo, ejecutar, `pg_dump` antes, orden respecto al código y vuelta atrás) y `BEGIN`/`COMMIT`;
  - la tabla `convocatoria_procedimiento` de `design.md` §7, con `CREATE TABLE IF NOT EXISTS` y el índice por `procedimiento_id`;
  - el CHECK de `errores_procesamiento.etapa` con `'procedimiento'`, conservando las etapas actuales;
  - un `DO $$` que verifique la tabla y la etapa.

  Actualizar igual `schema_init.sql` (tabla, CHECK y la lista de migraciones de su cabecera).
  Verificar en una base desechable (`createdb` temporal + `schema_init.sql`, lanzado por el usuario): la migración corre dos veces e imprime OK, una `confianza` de 1.5 falla por el CHECK y un error con etapa `procedimiento` entra. Dada por cubierta por el usuario el 2026-12-09: se verificó con el `DO $$` de la propia migración al aplicarla a la base real. La prueba en una base desechable no se hizo.
- [x] 2.2 (usuario) Tras `pg_dump`, aplicar la 018 a la base de ingesta. Verificar con `\d convocatoria_procedimiento` y con la consulta del CHECK de etapa. Hecho el 2026-12-09: aplicada por el usuario, con la tabla de 10 columnas, 0 filas y la etapa en el CHECK (consulta de solo lectura).

## 3. Conexión de solo lectura a la plataforma

- [x] 3.1 En `keywords/db.py`:
  - `_connect()` admite un prefijo de variables (`DB_` por defecto);
  - `conectar_plataforma()` abre con `PLATAFORMA_DB_*` una conexión en autocommit y `readonly=True`, y lanza `ValueError` si falta `PLATAFORMA_DB_NAME`.

  Añadir las variables, comentadas, a `.env.example`.
  Verificar con `tests/test_db.py` (casos nuevos con `psycopg2.connect` simulado): se usan las variables con prefijo, la sesión es de solo lectura, sin `PLATAFORMA_DB_NAME` hay `ValueError`, y `conectar()` sigue igual.
- [x] 3.2 (usuario) En la base de la plataforma, crear el rol de solo lectura con `SELECT` sobre `procedimiento` y `fase_procedimiento`. Claude prepara el SQL. Después, rellenar `PLATAFORMA_DB_*` en `.env`. Verificar con una consulta de solo lectura del catálogo desde el `.venv`. Hecho el 2026-12-09: `leer_catalogo()` devuelve 7 procedimientos de subvenciones (incluye «Subvención retroactiva», dado de alta desde la Consola).

## 4. Cliente de la Decisions API

- [x] 4.1 En `keywords/llm_estandarizador.py`, `decision(config, state, preguntas, timeout=TIMEOUT_S)`, con la constante `URL_DECISIONES`:
  - devuelve `(answers, usage)`;
  - lanza `ErrorHTTP` con la clave enmascarada si la respuesta es ≥ 400 y `ValueError` si falta `answers`;
  - deja pasar los errores de red.

  Actualizar el docstring del módulo.
  Verificar con `tests/test_llm.py` (`requests.post` simulado): cuerpo y URL enviados, respuesta 200, 402 con la clave enmascarada y respuesta sin `answers`.

## 5. Módulo `keywords/procedimientos.py`

- [x] 5.1 En `keywords/resumen.py`, extraer de `entrada()` la función pública `datos_bdns(meta)` (`{etiqueta: valor}` de los metadatos ya formateados: órgano, importes, plazo con la regla de `calculada` y listas). `entrada()` la usa con el mismo texto de salida, así que `VERSION_PROMPT` no cambia. Verificar: `tests/test_resumen.py` pasa sin tocarse, y un caso nuevo prueba `datos_bdns()`.
- [x] 5.2 Crear `keywords/procedimientos.py` con:
  - `MODELO`, `VERSION`, `version()`, `INSTRUCCIONES` (genéricas, sin nombres de procedimientos) y `SQL_CATALOGO` (subvenciones no archivados, con sus fases en orden);
  - `criterios(catalogo)`: uuid → texto con nombre, descripción, marca de predeterminado y fases;
  - `estado(meta, fragmentos)`: el objeto `state`, con `bdns`, `resumen` y `bases`, usando `resumen.datos_bdns()` y `resumen.seleccion()`;
  - `huella(state, criterios)` (`design.md` §3);
  - `validar(answers, ids)`: devuelve `(procedimiento_id, confianza, probabilidades)` o lanza `RespuestaNoValida`;
  - `cargar_config()` (código 2 con `LLM_PROVEEDOR=simulado`), `ServicioNoDisponible`, `AccesoDenegado` y `sugerir(config, state, criterios)`, con 2 intentos y la clasificación de fallos de §8.

  Verificar con `tests/test_procedimientos.py`:
  - un procedimiento con fases da el texto esperado y la marca de predeterminado;
  - un plazo `calculada` va como texto;
  - la huella cambia al tocar la descripción de un procedimiento, un fragmento o el resumen, y no cambia al reordenar las claves;
  - la validación rechaza un procedimiento que falta, un id que sobra, un valor fuera de rango, una suma de 0,9, un `refusal` y un tipo `score`;
  - 503 dos veces da `ServicioNoDisponible`, 402 da `AccesoDenegado` y 400 da el error de la convocatoria.

## 6. Registro de errores

- [x] 6.1 `Ejecucion.resolver_procedimientos()` en `keywords/registro_errores.py`: pasa a `resuelto` los errores `procedimiento` pendientes cuya convocatoria tiene sugerencia con `updated_at` posterior al error. Confirmar que `reprocesarErrores.py` no selecciona la etapa (su lista de etapas es cerrada). Verificar con `tests/test_registro_errores.py`: la SQL y sus parámetros, y que `procedimiento` no está en `ETAPAS_REPROCESABLES`, la lista con la que selecciona `reprocesarErrores.py`.

## 7. Tarea `sugerirProcedimiento.py`

- [x] 7.1 Crear `sugerirProcedimiento.py` con el patrón de `resumirConvocatorias.py`:
  - carga la configuración (código 2) y lee el catálogo de la plataforma (sin conexión o con menos de 2 procedimientos: `[AVISO]` y código 0);
  - pasadas `nuevas` y `cambios` sobre las no cerradas, por lotes de 50 por id, sin las que tienen 3 errores `procedimiento` pendientes;
  - compara huellas y envía a Jev con 8 hilos;
  - UPSERT de `convocatoria_procedimiento` en una transacción por lote y registro de los fallos con etapa `procedimiento`;
  - `resolver_procedimientos()` al final y, en el log, una línea por lote y tokens y coste totales;
  - `--limite`, `--codigo` (fuerza la clasificación, esté o no cerrada) y `--ensayo CSV` (sesión de solo lectura, sin errores ni escritura; columnas de `specs` con una por procedimiento).

  Verificar con `tests/test_sugerir_procedimiento.py` (base y cliente falsos):
  - una convocatoria sin sugerencia se envía y se guarda;
  - con la misma huella no se envía;
  - con huella distinta se reenvía;
  - una cerrada no entra salvo con `--codigo`;
  - el tope de 3 errores se respeta;
  - `ServicioNoDisponible` da código 0 sin errores registrados y `AccesoDenegado` da código 1;
  - una respuesta no válida registra un error y no escribe la fila;
  - `--ensayo` no escribe y produce el CSV;
  - `--limite` cuenta primero las nuevas.
- [x] 7.2 (usuario) Ensayo real: `python sugerirProcedimiento.py --ensayo sugerencias.csv --limite 30`. Revisar juntos el CSV: encaje del CDTI, reparto entre procedimientos parecidos, idioma y coste. Verificar: el CSV revisado y el visto bueno del usuario, o los ajustes en `INSTRUCCIONES` (subiendo `VERSION`). Hecho el 2026-12-09: 30 convocatorias, 0,0054 $; CDTI INNTERCONECTA, 64 % CDTI con las bases. Sin cambios en `INSTRUCCIONES`: la mejora pasa por las descripciones del catálogo. El usuario lanzó después la pasada con escritura.

## 8. Proceso diario y documentación

- [x] 8.1 En `ejecutar_ingesta.bat`, paso nuevo `9/10 sugerirProcedimiento` después de `resumirConvocatorias` (la estandarización pasa a 10/10), con `LIMITE_PROCEDIMIENTOS=2000` y su comentario (coste y por qué va ahí). Actualizar la cabecera y la numeración de los pasos. Verificar leyendo el `.bat` y con una ejecución del usuario (el paso aparece en su sitio y termina con código 0). Activado el 2026-12-09, tras la 9.1; la primera ejecución diaria del `.bat` lo confirmará.
- [x] 8.2 `CLAUDE.md`: el mapa del código (`keywords/procedimientos.py`, `sugerirProcedimiento.py`, `conectar_plataforma()`, `decision()`), una sección "Sugerencia de procedimiento" (catálogo de la plataforma de solo lectura, Jev y la Decisions API, huella, qué no hacer) y los 10 pasos del `.bat`. Actualizar también la nota de `schema_init.sql` (incluye la 018). Verificar leyendo el diff.

## 9. Integración

- [x] 9.1 (usuario) Primera ejecución con escritura: `python sugerirProcedimiento.py --limite 2000`. Verificar con `SELECT procedimiento_id, count(*) FROM convocatoria_procedimiento GROUP BY 1`: hay una fila por convocatoria no cerrada, menos las que tienen errores. Una segunda ejecución inmediata no envía nada ("0 pendientes"). Hecho el 2026-12-09: 1.471 filas (todas las no cerradas), 0 errores, 7 probabilidades por fila que suman 1, 0,22 $. Segunda pasada (ensayo): `cambios: 1471 revisadas, 0 enviadas`.
- [x] 9.2 Ejecutar toda la batería (`python -m unittest discover tests`) y `openspec validate sugerencia-procedimiento --strict`. Verificar: todo en verde.
