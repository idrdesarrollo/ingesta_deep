# Proposal

## Why

De BDNS solo tenemos de las bases reguladoras un enlace y una cita en texto (`url_bases_reguladoras`, `bases_reguladoras`), no su contenido. Además, el enlace a veces lleva a la portada del BOE o a la orden que **modifica** las bases en lugar de a las bases. Del BOE solo nos llegan los extractos que BDNS reenvía como anuncios. Queremos mejorar la información de las convocatorias que ya tenemos con lo que publica el BOE (bases, convocatoria completa, extractos y modificaciones), y dejar montada la extracción del BOE para ampliarla más adelante a toda su información. Por ahora, solo el BOE: los boletines autonómicos y provinciales quedan para después.

Medido el 2026-12-14 (8.759 convocatorias): unas 320 llegan a sus bases en el BOE. De ellas, 238 tienen el identificador `BOE-A-…` en el enlace, 69 un enlace ELI y unas 10 solo la cita de una orden o un real decreto estatal. Unas 50 son no cerradas. El resto son autonómicas y locales, cuyas bases están en su boletín.

## What Changes

Las dos vías guardan en las mismas tablas. Un documento del BOE se guarda una sola vez y queda unido a todas las convocatorias que le corresponden.

- **Vía A, tarea nueva `boeBases.py` (bases de nuestras convocatorias):**
  - Busca las bases de cada convocatoria en el BOE, en este orden:
    1. el identificador `BOE-A-…` del enlace (quitando los espacios que a veces lleva dentro);
    2. el enlace ELI;
    3. la cita formal del campo `bases_reguladoras` (por ejemplo, «Orden CUD/508/2021, de 25 de mayo»), convertida en ELI. Solo vale para órdenes y reales decretos estatales: una cita autonómica no se encuentra en el BOE y queda como «no encontrada».
  - Si el documento encontrado es una orden que modifica las bases, sube a la orden original. Las dos quedan unidas a la convocatoria: la original como `bases` y la otra como `modificacion`.
  - Guarda también las modificaciones posteriores de las bases que constan en el BOE.
  - Solo vuelve a buscar cuando cambian el enlace o la cita de la convocatoria. Las bases de las no cerradas se revisan cada 30 días para recoger modificaciones nuevas.
- **Vía B, tarea nueva `boeSumario.py` (lectura diaria del BOE):**
  - Lee el sumario de cada día desde el último leído hasta hoy (con un tope de días), en las secciones I, III y V-B.
  - Guarda los documentos de ayudas: materias «Ayudas» o «Subvenciones», o tipo «Subvenciones (SNPS)».
  - Une cada documento a nuestras convocatorias cuando hay una clave segura:
    - el código `BDNS(Identif.)` de los extractos y los anuncios;
    - las referencias del BOE, para unir una modificación a las convocatorias que ya tienen esas bases.

    Lo que todavía no tiene convocatoria queda guardado y se une cuando llega.
  - Un día sin BOE (domingos) no es un error. `--desde` permite leer días anteriores.
- **De cada documento se guardan:**
  - los metadatos (departamento, rango, número oficial, fechas, ELI, vigencia y derogación);
  - las materias y las referencias anteriores y posteriores;
  - el texto plano;
  - una huella, para saber si cambia.
- **Primero un ensayo sin escribir en la base.** Las dos tareas tienen `--ensayo CSV`: base de ingesta en solo lectura, un CSV con lo que guardarían y el texto de una muestra para leerlo. Con el ensayo se decide si el texto de las bases pasa a `documento_chunks`, donde lo aprovecharían la clasificación por bloques, el resumen y la estandarización. Esa decisión, y su implementación si es que sí, quedan fuera de este cambio.
- **Errores:**
  - El BOE sin responder (red, 429 o 5xx tras reintentar) → `[AVISO]` y código 0; lo pendiente se recoge al día siguiente.
  - Fallo de un documento o de una convocatoria (XML que no se entiende, error al guardar) → etapa nueva `boe` en `errores_procesamiento`, con un tope de 3 pendientes.
- **Proceso diario:** dos pasos nuevos en `ejecutar_ingesta.bat` (rama `main-python`) y en `tareas.py` y `robot.yaml` (rama `main`, versión Robocorp).
- **Fuera de alcance:**
  - boletines autonómicos y provinciales;
  - trocear el texto en `documento_chunks` y calcular embeddings;
  - legislación consolidada (texto vigente con las modificaciones ya aplicadas);
  - las secciones del BOE sin relación con ayudas;
  - crear convocatorias a partir del BOE (las convocatorias siguen viniendo solo de BDNS).

## Capabilities

### New Capabilities
- `extraccion-boe`: obtención de documentos del BOE relacionados con ayudas, por las bases de nuestras convocatorias y por la lectura diaria del sumario, su almacenamiento con metadatos, referencias y texto, y su unión con las convocatorias.

### Modified Capabilities
- `registro-errores-procesamiento`: se añade la etapa `boe` y cómo se registran y se cierran sus errores. Parte de la lista de etapas actual, con `anuncio` (de `revision-bdns-y-anuncios`) y `procedimiento` (de `sugerencia-procedimiento`, retirada pero aún permitida en la base); los dos se archivaron el 2026-12-14.

## Impact

- **Base de datos:** la migración `020_boe.sql` crea las tablas de documentos del BOE, de la unión convocatoria-documento, del estado de la búsqueda de bases por convocatoria y de los sumarios leídos, y añade `boe` al CHECK de etapa de `errores_procesamiento`. `schema_init.sql` se actualiza igual. La migración la ejecuta el usuario, con `pg_dump` antes.
- **Código nuevo:**
  - `keywords/boe.py`: cliente de la API de datos abiertos del BOE, lectura del XML, citas y ELI, y modificaciones;
  - `boeBases.py` y `boeSumario.py`;
  - sus tests.
- **Código modificado:**
  - `keywords/registro_errores.py`: cierre de los errores `boe`;
  - `ejecutar_ingesta.bat` y, en `main`, `tareas.py` y `robot.yaml`;
  - `CLAUDE.md` y `README.md`.
- **Sin cambios:** el UPSERT de `datBBDD.py` (las tablas nuevas son aparte), las tablas `anuncios` y `documento_chunks`, la imagen docker y las dependencias (`requests` y la biblioteca estándar bastan).
- **Servicio externo:** API pública de datos abiertos del BOE, sin clave ni coste. Una pausa entre peticiones y un User-Agent genérico. Un día normal son unas 60-130 peticiones (sumario y XML de las secciones I, III y V-B).
- **Riesgo:**
  - El BOE responde HTTP 200 también cuando un documento o un ELI no existen (con un XML de error o una página HTML): hay que distinguirlo por el contenido.
  - El filtro por materias puede dejar fuera algún documento de ayudas; el ensayo lo mide antes de dar el filtro por bueno.
