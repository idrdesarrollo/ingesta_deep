# Tasks

## 1. Esquema (migración 017)

- [x] 1.1 Escribir `migrations/017_revision_bdns_anuncios.sql` con cabecera, `BEGIN;`…`COMMIT;` y un `DO $$` de verificación. Contenido:
  - las columnas `convocatorias.bdns_hash` y `convocatorias.revisada_at`;
  - la tabla `anuncios` con su PK `(convocatoria_id, num_anuncio)`, su FK `ON DELETE CASCADE` y el índice GIN `spanish`;
  - el CHECK de `etapa` con `anuncio`, conservando las etapas de la 016 (`bloque`, `resumen` y `objetivo` incluidas);
  - la columna `convocatorias.resumen_huella` (D11);
  - la tabla `objetivo_fuentes` con sus claves foráneas `ON DELETE CASCADE` y el índice por `chunk_id`, la copia de las citas actuales, `DROP COLUMN objetivo_fuentes` y `chk_conv_objetivo` sin la parte de las fuentes (D12). El `DO $$` comprueba que las filas copiadas coinciden con las citas válidas;
  - en la cabecera, la vuelta atrás y el recordatorio de `pg_dump`.

  Verificar que el archivo es re-ejecutable (todo con `IF NOT EXISTS` / `DROP CONSTRAINT IF EXISTS`), leyéndolo; no se ejecuta contra la base.
- [x] 1.2 Reflejar la 017 en `schema_init.sql`:
  - columnas en `convocatorias` (`bdns_hash`, `revisada_at`, `resumen_huella`, y sin `objetivo_fuentes`);
  - tabla e índice `anuncios`;
  - tabla e índice `objetivo_fuentes` y `chk_conv_objetivo` nuevo;
  - CHECK de `errores_procesamiento`;
  - la lista de migraciones incluidas en la cabecera.

  Verificar con un diff de `schema_init.sql` revisado contra la 017.
- [x] 1.3 Mostrar el diff de la 017 y `schema_init.sql` y esperar aprobación del esquema. Recordar al usuario el `pg_dump` antes de que la aplique. Verificación: confirmación explícita del usuario. (aplicada por el usuario el 2026-11-24, antes del backup; verificada en solo lectura)

## 2. Etapa `anuncio` en el registro de errores

- [x] 2.1 Añadir `anuncio` a `ETAPAS_REPROCESABLES` en `keywords/registro_errores.py` y a su docstring. Verificar con un test nuevo en `tests/test_registro_errores.py`: `cerrar_pendientes(..., 'resuelto')` incluye `anuncio` en las etapas que cierra, y `tests/test_reprocesar_errores.py` sigue pasando.

## 3. Carga: UPSERT completo, anuncios y huella (`keywords/datBBDD.py`)

- [x] 3.1 UPSERT completo según D5: los 10 campos más `bdns_hash = NULL`. Verificar con un test en `tests/test_datbbdd_lotes.py` que comprueba que el `DO UPDATE SET` contiene cada columna de la lista y no contiene `id`, `fuente`, `procesada` ni `created_at`.
- [x] 3.2 Pasar el HTML de los anuncios a texto plano con `html.parser` (D6). Verificar con un test:
  - el `texto` del anuncio 222621, guardado como fixture recortada en `tests/`, empieza por «Primero. Beneficiarios.» con un salto de línea entre párrafos;
  - las entidades se decodifican;
  - `None` y `''` dan `None`.
- [x] 3.3 Añadir la fase `_guardar_anuncios`: DELETE de los que BDNS ya no lista, y luego INSERT … ON CONFLICT DO UPDATE … WHERE IS DISTINCT FROM. Va después de documentos, con `_fase('anuncio', …)`; las completas son `puntuadas ∩ embebidas ∩ con_anuncios`. Verificar con tests en `tests/test_datbbdd_lotes.py`:
  - un lote con anuncios produce las 2 sentencias con los valores esperados;
  - una lista vacía borra todos;
  - si fallan los anuncios de una convocatoria, se registra un error `anuncio` solo para ella y ella queda puntuada y con embedding con resultado `error`;
  - el número de sentencias de un lote de 50 es igual al de uno de 5.
- [x] 3.4 Calcular la huella (D1) y añadir el atajo «sin cambios» (D3): un SELECT de las huellas del lote; las iguales salen de las fases 2 a 6 con resultado `ok` y sus errores reprocesables se cierran como `resuelto`; al final, `[lote] sin cambios: N de M`. Verificar con tests:
  - la huella no cambia si solo cambia `advertencia` ni con otro orden de claves;
  - una convocatoria con la huella igual no ejecuta UPSERT, documentos, anuncios, scoring ni embedding;
  - una con la huella distinta o vacía pasa por todas las fases.
- [x] 3.5 Añadir la anotación final por lote (D4): `revisada_at` para todas las pedidas a BDNS y la huella solo para las completas y las sin cambios; un fallo se registra como `cierre` sin cambiar resultados. Verificar con tests:
  - `ok`, `no_existe`, `no_canonica` y `error` aparecen en el VALUES;
  - la huella va solo en las completas;
  - si falla el embedding, la huella va NULL;
  - un fallo del UPDATE no cambia el dict de resultados.
- [x] 3.6 Pasar la suite completa: `.venv\Scripts\python.exe -m unittest discover tests`. Lo que se espera: todos en verde, incluidos los existentes de `test_datbbdd_lotes`, `test_datbbdd_errores`, `test_tareas_carga` y `test_reprocesar_errores`; ajustar los que cuenten sentencias por lote.

## 4. Tarea de revisión (`updateInfo.py`)

- [x] 4.1 Añadir `datBBDD.select_convocatorias_a_revisar(db, limite)` con la consulta de D7 (grupo con `fecha_fin_origen`, cadencia por días, orden y LIMIT). Verificar con un test que comprueba los filtros del SQL generado y los parámetros. Además, con el visto bueno del usuario, ejecutarlo en sesión de solo lectura contra la base: los recuentos por grupo cuadran con un recuento por estado y `fecha_fin_origen` hecho en ese momento (el 2026-11-24 eran 994, 2.098 y 5.264).
- [x] 4.2 Reescribir `updateInfo.py` con `argparse` (`--limite`, 2.000 por defecto; `--codigo`; `--dry-run`), `pausa=0.5` y el cierre por `no_existe`/`no_canonica`; imprimir un resumen por grupo y por resultado. Verificar actualizando `tests/test_update_info.py`:
  - `--dry-run` no llama a `procesar_convocatorias` ni escribe;
  - `--codigo` no consulta la cadencia;
  - se pasa `pausa=0.5`;
  - siguen pasando los casos de cierre y de error que no cierra.
- [x] 4.3 Añadir el paso 3/9 `updateInfo.py --limite %LIMITE_REVISION%` a `ejecutar_ingesta.bat`, renumerar los pasos (cabecera incluida) y añadir la variable con su comentario. Verificar leyendo el `.bat`: orden `convRecientes`, `reprocesarErrores`, `updateInfo`, `updateConvoca`, `resolverHistorial`, docker, `clasificarBloques`, `resumirConvocatorias`, estandarización, y el `|| goto :fallo` del paso nuevo.

## 5. Resumen al día y fuentes del objetivo (`keywords/resumen.py`, `resumirConvocatorias.py`)

- [x] 5.1 Añadir `SQL_HUELLA` (D11) a `keywords/resumen.py`, que la consulta de entrada devuelva la huella de cada convocatoria y que el UPDATE la guarde con el título y el resumen. Subir `VERSION_PROMPT` solo si cambian el prompt o `entrada()`. Verificar con un test: la huella leída es la que se guarda, y la expresión no incluye `estado_vigencia`, regiones ni sectores.
- [x] 5.2 Añadir la siembra y la pasada de cambios (D11), antes de la del objetivo: siembra en una sentencia, salvo con `--ensayo`; cambios con la misma espera, el tope de 3 errores `resumen` y el mismo `--limite`. Verificar con tests en `tests/test_resumir_convocatorias.py`:
  - la siembra no llama al modelo y no se ejecuta con `--ensayo`;
  - una resumida con la huella distinta se envía y se guardan el título, el resumen, el objetivo y la huella nuevos;
  - si falla, no se escribe nada en ella y se registra un error `resumen`;
  - `--limite` cuenta las tres pasadas.
- [x] 5.3 Cambiar `Ejecucion.resolver_resumenes()` para que resuelva solo las convocatorias con `titulo` y la huella al día. Verificar con un test en `tests/test_registro_errores.py`: el error de una resumida con la huella desfasada sigue pendiente.
- [x] 5.4 Escribir las fuentes del objetivo en `objetivo_fuentes` (D12): UPDATE del objetivo, DELETE de las fuentes anteriores e INSERT de las nuevas en una transacción por lote; ninguna lectura ni escritura de la columna antigua. Verificar con tests:
  - un lote produce las 3 sentencias dentro de la misma transacción, y un fallo deshace las tres;
  - las fuentes guardan el orden de la cita.
- [x] 5.5 Añadir a la pasada del objetivo las convocatorias de origen `bases` sin ninguna fuente. Verificar con un test del SQL de selección y con uno de la regla «no sustituir un `bdns` por otro `bdns`», que sigue igual.
- [x] 5.6 Pasar la suite completa en verde.

## 6. Documentación

- [x] 6.1 Actualizar `CLAUDE.md`:
  - la tarea de revisión: cadencia (con el origen del fin en el grupo 2), tope y lugar en el `.bat`, y el orden de los 9 pasos en la entrada de `ejecutar_ingesta.bat`;
  - la huella: qué significa, que el UPSERT la vacía y cómo forzar un reprocesado con `UPDATE convocatorias SET bdns_hash = NULL`;
  - la tabla `anuncios`;
  - la etapa `anuncio`;
  - `schema_init.sql` «incluye … 017»;
  - en «Trampas conocidas», no escribir la huella en el UPSERT (D2);
  - en «Título, resumen y objetivo»: la huella de los datos clave y la pasada de cambios, que ya no es «una sola vez», y la tabla `objetivo_fuentes` en lugar del array. Cambiar la trampa del UPSERT (`objetivo_fuentes` ya no es una columna) y añadir: la expresión `SQL_HUELLA` vive solo en `keywords/resumen.py`.

  Verificar releyendo las secciones afectadas.

## 7. Integración (con aprobación del usuario en cada paso)

- [x] 7.1 Con la migración ya aplicada por el usuario, ejecutar `python updateInfo.py --dry-run` y revisar el recuento por grupo. No escribe nada.
- [ ] 7.2 Pedir confirmación y lanzar el ensayo `python updateInfo.py --limite 50`. Comprobar, con un SELECT de solo lectura:
  - que hay filas en `anuncios` (la convocatoria 934425 si entra, o la que se pase con `--codigo 934425`);
  - que las 50 tienen `bdns_hash` y `revisada_at`.

  Después, `python updateInfo.py --codigo <una de ellas>` imprime «sin cambios: 1 de 1» y no crea fila nueva en `scoring_results`. Medir el tiempo por convocatoria.
- [ ] 7.3 Proponer `LIMITE_REVISION` a partir de la medición, fijarlo en el `.bat` y mostrar el diff final de la rama para su aprobación antes del commit.
- [ ] 7.4 Pedir confirmación y lanzar `python resumirConvocatorias.py --desde %RESUMEN_DESDE% --limite 20`. Comprobar con un SELECT de solo lectura:
  - que todas las resumidas tienen `resumen_huella`;
  - que la pasada de cambios solo envió las que cambiaron sus datos clave en la revisión del 7.2;
  - que `objetivo_fuentes` tiene las mismas citas que antes de la migración más las nuevas.
