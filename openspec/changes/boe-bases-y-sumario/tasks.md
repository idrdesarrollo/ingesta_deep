# Tasks

## 1. Esquema

- [ ] 1.1 Crear `migrations/020_boe.sql`:
  - cabecera (motivo, ejecutar, `pg_dump` antes, orden respecto al código y vuelta atrás) y `BEGIN`/`COMMIT`;
  - las tablas `boe_documentos`, `boe_referencias`, `convocatoria_boe`, `boe_bases_busqueda` y `boe_sumarios` de `design.md` §2, con `CREATE TABLE IF NOT EXISTS`, sus CHECK, FK e índices;
  - el CHECK de `errores_procesamiento.etapa` con `'boe'`, conservando las etapas actuales (`procedimiento` incluida);
  - un `DO $$` que verifique las cinco tablas, sus índices y la etapa.

  Actualizar igual `schema_init.sql` (tablas, CHECK, lista de migraciones de la cabecera y verificación final) y la nota de `CLAUDE.md` sobre lo que incluye.
  Verificar leyendo el diff y con la ejecución del usuario (1.2).
- [ ] 1.2 (usuario) Tras `pg_dump` (`backup_oceano_azul.bat`), aplicar la 020 a la base de ingesta. Claude da el comando. Verificar: la migración imprime `OK`, y una consulta de solo lectura muestra las cinco tablas vacías y `boe` en el CHECK de etapa.

## 2. Módulo `keywords/boe.py`: lectura y búsqueda, sin base de datos

- [ ] 2.1 Cliente HTTP (`design.md` §6):
  - sesión con User-Agent genérico, pausa de 0,5 s, timeout de 30 s y 3 intentos ante red, 429 o 5xx;
  - `ServicioNoDisponible` cuando se agotan los intentos;
  - `sumario(fecha)` (None si es un día sin BOE) y `documento(identificador)`/`documento_eli(url)` (None si «no encontrado»: raíz `<error>` o respuesta que no es XML con raíz `<documento>`);
  - rechazo de respuestas con `<!DOCTYPE` o `<!ENTITY`.

  Verificar con `tests/test_boe.py` (`requests` simulado): 404 del sumario → None; XML `<error>` → None; HTML de un ELI → None; 503 tres veces → `ServicioNoDisponible`; 503 y luego 200 → documento; DOCTYPE → rechazado; la pausa se respeta.
- [ ] 2.2 Lectura del XML a un documento: metadatos, materias, tipo, referencias (sentido, referencia, relación, texto), `bdns_identif`, texto con un párrafo por línea, número de artículos y huella. Usar como fixtures los XML reales ya descargados (`BOE-A-2026-25274`, `BOE-B-2026-39753`, `BOE-A-2014-8217`), copiados a `tests/fixtures/boe/`. Verificar en `tests/test_boe.py`:
  - el extracto da `bdns_identif = '945465'` y tipo `63`;
  - las bases de 2014 dan 10 artículos y la referencia posterior `BOE-A-2026-32`;
  - la orden de 2026 da las materias 420 y 6800;
  - la misma entrada da la misma huella.
- [ ] 2.3 Búsqueda (`design.md` §3), en funciones puras:
  - identificador del enlace (con espacios);
  - ELI del enlace;
  - cita convertida en ELI (Orden, Real Decreto, Real Decreto-ley; con prefijo y sin él);
  - validación del documento contra la cita;
  - detección de orden modificadora y selección de las posteriores que se descargan;
  - filtro de relevancia del sumario.

  Verificar en `tests/test_boe.py`:
  - `BOE-A-2010- 17455` → `BOE-A-2010-17455`;
  - «Orden CUD/508/2021, de 25 de mayo» → `/eli/es/o/2021/05/25/cud508`;
  - «Real Decreto 609/2026, de 22 de julio» → `/eli/es/rd/2026/07/22/609`;
  - una orden autonómica sin prefijo estatal también genera su ELI, pero un documento con otro número oficial no se valida;
  - el enlace a `www.boe.es` no da identificador;
  - una referencia anterior «MODIFICA» hacia unas bases marca la orden como modificadora;
  - un documento sin las materias 420 o 6800 ni el tipo 63 no es relevante.

## 3. Ensayos con datos reales (antes de escribir en la base)

- [ ] 3.1 `boeBases.py --ensayo CSV` (`design.md` §3 y §7): pasadas, `--limite` y `--codigo`, subida desde modificadoras (hasta 3 niveles) y posteriores, en sesión de solo lectura; CSV y textos de muestra en `output/boe/muestra/`. Las relaciones de modificación se dejan provisionales hasta el ensayo. Verificar con `tests/test_boe_bases.py` (base y cliente falsos):
  - una convocatoria con identificador, otra con ELI, otra solo con cita y otra `sin_via` (esta sin peticiones);
  - el caso HAC/1567/2025 → HAP/1405/2014 (`bases` + `modificacion`);
  - en ensayo no hay ninguna escritura ni ningún error registrado.
- [ ] 3.2 `boeSumario.py --ensayo CSV` (`design.md` §4 y §7): días desde/hasta, secciones 1, 3 y 5B, filtro, CSV con los guardados y con los descartados de títulos sospechosos. Verificar con `tests/test_boe_sumario.py`:
  - un día con un documento relevante y otro no;
  - un domingo (404) sin error;
  - el rango `--desde`/`--hasta`;
  - en ensayo no hay escritura.
- [ ] 3.3 (usuario) Ensayos reales: `python boeBases.py --ensayo bases.csv` y `python boeSumario.py --ensayo sumario.csv --desde 2026-12-01 --hasta 2026-12-12`. Revisar juntos:
  - cuántas búsquedas encuentran documento, por vía;
  - las modificadoras detectadas y el recuento de relaciones (`<palabra>`) que aparecen;
  - los descartados sospechosos del filtro;
  - los textos de muestra.

  Fijar en `keywords/boe.py` y en `design.md` la lista definitiva de relaciones y de materias. Verificar: el visto bueno del usuario a los CSV, o los ajustes hechos y los tests en verde.

## 4. Escritura en la base y errores

- [ ] 4.1 Guardado de un documento y sus referencias (UPSERT por identificador; las referencias se reemplazan; `revisado_at` siempre y el resto solo si cambia la huella). Uniones de la vía A en la transacción de cada convocatoria, con `boe_bases_busqueda`. Verificar con tests (base falsa):
  - el mismo documento por las dos vías queda una sola vez;
  - una huella distinta actualiza;
  - una búsqueda sin cambios de entrada no vuelve a pedirse;
  - una búsqueda `revision` de hace más de 30 días sí.
- [ ] 4.2 Sumario con escritura: transacción por día (documentos y anotación del día juntos), reintento al empezar de los identificadores con errores `boe` pendientes por debajo del tope, y tope `MAX_DIAS` con aviso. Verificar con tests: un corte a mitad de día no anota el día; el día siguiente al último leído es el primero de la ejecución; con 40 días pendientes se leen 30 y se avisa.
- [ ] 4.3 Unión final común a las dos tareas (`design.md` §5): `bdns_identif` (con rol `extracto` o `convocatoria`) y `referencia`, idempotente. Verificar con tests: un extracto cuyo código BDNS llega un día después se une ese día; una modificación del sumario se une a las convocatorias que ya tienen esas bases; ejecutar la unión dos veces no duplica.
- [ ] 4.4 Errores `boe` en `keywords/registro_errores.py`: registrar con `contexto` (identificador o fecha y vía), tope de 3 pendientes por convocatoria o identificador, y `resolver_boe()`, que cierra los que tienen documento, búsqueda o día guardado después del error. `reprocesarErrores.py` no los selecciona. Verificar con `tests/test_registro_errores.py`:
  - cierra solo los guardados después del error;
  - `ServicioNoDisponible` no registra nada;
  - la etapa `boe` no está entre las reprocesables.
- [ ] 4.5 (usuario) Primera pasada con escritura:
  - `python boeBases.py`;
  - `python boeSumario.py --desde <fecha acordada>`, en tandas de 30 días.

  Verificar con consultas de solo lectura:
  - número de documentos y de uniones por rol y vía;
  - convocatorias con `bases`;
  - que una segunda ejecución inmediata de `boeBases.py` no hace peticiones (solo `revision` vencidas, que no habrá).

## 5. Proceso diario, Robocorp y documentación

- [ ] 5.1 `ejecutar_ingesta.bat` (rama `main-python`): pasos `boeSumario` y `boeBases` después de `resolverHistorial` y antes de docker (11 pasos), con su comentario (qué hacen, por qué ahí, avisos con código 0) y la cabecera y numeración al día. Verificar leyendo el `.bat` y con una ejecución del usuario en la que los pasos salen en su sitio y terminan con código 0.
- [ ] 5.2 `CLAUDE.md` y `README.md` (rama `main-python`):
  - en el alcance, la fuente nueva (solo BOE);
  - en el mapa del código, `keywords/boe.py`, `boeBases.py` y `boeSumario.py`;
  - una sección «BOE (bases y sumario)» con las vías, las tablas, las uniones por clave segura, «no encontrado» con HTTP 200 y qué no hacer (no unir por parecido de título, no meter las tablas en el UPSERT);
  - los 11 pasos.

  Verificar leyendo el diff.
- [ ] 5.3 Fusionar `main-python` en `main` (versión Robocorp) y añadir allí `boeSumario` y `boeBases` a `tareas.PASOS`, sus tareas en `robot.yaml` y la nota de `CLAUDE.md`/`README.md` de esa rama. Verificar con la tarea `Tests` de rcc en verde.

## 6. Integración

- [ ] 6.1 Ejecutar toda la batería (`python -m unittest discover tests`) y `openspec validate boe-bases-y-sumario --strict`. Verificar: todo en verde.
- [ ] 6.2 (usuario) Decidir, con los datos guardados, si el texto de las bases pasa a `documento_chunks`. Si es que sí, abrir un cambio aparte. Verificar: la decisión anotada en este `tasks.md`.
