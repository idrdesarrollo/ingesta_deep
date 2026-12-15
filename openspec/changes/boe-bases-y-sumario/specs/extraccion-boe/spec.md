# Spec Delta

## Purpose

Obtener del BOE los documentos relacionados con ayudas (bases reguladoras, convocatorias completas, extractos y sus modificaciones), guardarlos con sus metadatos, referencias y texto, y unirlos a las convocatorias que ya vienen de BDNS. Se llega a ellos por dos vías: buscando las bases de cada convocatoria y leyendo el sumario diario del BOE.

## ADDED Requirements

### Requirement: Documento del BOE guardado una sola vez
Cada documento del BOE SHALL guardarse una sola vez, identificado por su identificador del BOE (`BOE-A-…` o `BOE-B-…`), llegue por la vía que llegue. Se guarda con:
- sección y subsección, departamento, rango, número oficial, título, fecha de la disposición, fecha de publicación, enlace ELI y enlace al PDF;
- su estado de vigencia y derogación;
- sus materias (código y nombre) y, en los anuncios, su tipo;
- sus referencias anteriores y posteriores (identificador, relación y texto);
- el código BDNS que cite el texto, si lo cita (`BDNS(Identif.):NNN`);
- su texto plano;
- una huella del contenido;
- la fecha en que se descargó y la de la última revisión.

Si un documento ya guardado se vuelve a descargar con otra huella, SHALL actualizarse. Si la huella es la misma, solo cambia la fecha de revisión.

#### Scenario: Mismo documento por las dos vías
- **WHEN** unas bases llegan primero por el sumario diario y después como bases de una convocatoria
- **THEN** hay un solo registro de ese documento, unido a esa convocatoria

#### Scenario: Documento que cambia en el BOE
- **WHEN** al revisar unas bases, el BOE añade una referencia posterior nueva
- **THEN** el documento se actualiza con la nueva referencia y una huella distinta

### Requirement: Documento inexistente
Una consulta al BOE de un identificador o de un ELI que no existen SHALL tratarse como «no encontrado», aunque el BOE responda con HTTP 200 (con un XML de error o una página HTML en lugar del documento). Un «no encontrado» MUST NOT registrarse como error ni guardar ningún documento.

#### Scenario: Cita autonómica convertida en ELI
- **WHEN** la cita «Orden AGM/5/2024, de 13 de febrero» se convierte en un ELI estatal que el BOE no tiene y responde con una página HTML
- **THEN** la búsqueda queda como «no encontrada», sin documento ni error

### Requirement: Búsqueda de las bases de una convocatoria
Para cada convocatoria, la tarea de bases SHALL buscar sus bases reguladoras en el BOE probando, en este orden, y quedándose con la primera que encuentre un documento:
1. un identificador `BOE-A-AAAA-N` en el enlace de bases de BDNS, aceptando espacios dentro (`BOE-A-2010- 17455` es `BOE-A-2010-17455`);
2. un enlace ELI del BOE en ese enlace;
3. la cita formal de una orden o un real decreto estatal en el texto de bases de BDNS (por ejemplo «Orden CUD/508/2021, de 25 de mayo» o «Real Decreto 609/2026, de 22 de julio»), convertida en su ELI.

Cada convocatoria SHALL quedar con el resultado de la búsqueda: `encontrada` (con la vía y el documento), `no_encontrada` (había una vía, pero el BOE no tiene el documento) o `sin_via` (ni identificador, ni ELI, ni cita estatal). La búsqueda SHALL repetirse solo cuando cambian el enlace o el texto de bases de la convocatoria en BDNS.

#### Scenario: Enlace a la portada del BOE con cita válida
- **WHEN** el enlace de bases es `www.boe.es` y el texto de bases empieza por «Orden CUD/508/2021, de 25 de mayo, por la que se establecen las bases reguladoras…»
- **THEN** se encuentra `BOE-A-2021-8863` por la vía de la cita

#### Scenario: Identificador con espacio
- **WHEN** el enlace de bases es `https://www.boe.es/diario_boe/txt.php?id=BOE-A-2010- 17455`
- **THEN** se busca y se encuentra `BOE-A-2010-17455` por la vía del identificador

#### Scenario: Convocatoria sin vía
- **WHEN** el enlace lleva a la sede de un ayuntamiento y el texto no cita ninguna norma estatal
- **THEN** queda como `sin_via` y no se hace ninguna petición al BOE

#### Scenario: Sin cambios en BDNS
- **WHEN** una convocatoria ya buscada no ha cambiado su enlace ni su texto de bases
- **THEN** la ejecución siguiente no vuelve a consultar el BOE por ella

### Requirement: Bases a partir de una orden modificadora
Si el documento encontrado para una convocatoria es una norma que modifica otra (según sus referencias anteriores en el BOE), y la norma modificada es la que establece las bases, la tarea SHALL guardar las dos y unirlas a la convocatoria: la modificada con el papel `bases` y la modificadora con el papel `modificacion`. La subida SHALL limitarse a 3 niveles.

#### Scenario: Enlace a la orden que modifica las bases
- **WHEN** el enlace de una convocatoria lleva a `BOE-A-2026-32` (Orden HAC/1567/2025, que modifica la Orden HAP/1405/2014 de bases)
- **THEN** la convocatoria queda unida a `BOE-A-2014-8217` como `bases` y a `BOE-A-2026-32` como `modificacion`

### Requirement: Modificaciones posteriores de las bases
Por cada documento de bases, la tarea SHALL guardar y unir a la convocatoria, con el papel `modificacion`, las normas que lo modifican, corrigen o derogan según sus referencias posteriores en el BOE. Las bases unidas a convocatorias no cerradas SHALL volver a revisarse en el BOE cada 30 días para recoger modificaciones nuevas.

#### Scenario: Bases modificadas después
- **WHEN** las bases de una convocatoria abierta tienen como referencia posterior una orden que modifica sus artículos 2, 5, 6 y 7
- **THEN** esa orden se guarda y queda unida a la convocatoria como `modificacion`

### Requirement: Lectura diaria del sumario del BOE
La tarea del sumario SHALL leer el sumario del BOE de cada día desde el siguiente al último leído hasta hoy, con un tope de días por ejecución, y anotar cada día leído. Por defecto, la primera vez SHALL empezar en el día anterior a la ejecución. Con `--desde AAAA-MM-DD` SHALL leer desde ese día, aunque ya estuviera leído.

De cada sumario SHALL revisar los documentos de las secciones I (disposiciones generales), III (otras disposiciones) y V-B (otros anuncios oficiales). Guardará los que sean de ayudas: con la materia «Ayudas» o «Subvenciones», o con el tipo de anuncio «Subvenciones (SNPS)».

Un día sin BOE (el BOE responde que el sumario no existe) SHALL anotarse como leído sin documentos, sin error.

#### Scenario: Día con documentos de ayudas
- **WHEN** el sumario del 1 de diciembre de 2026 trae en la sección III la Orden ITU/1291/2026 de bases (materias «Ayudas» y «Subvenciones») y en la V-B un extracto de tipo «Subvenciones (SNPS)»
- **THEN** se guardan los dos documentos y el día queda anotado como leído

#### Scenario: Domingo
- **WHEN** se lee el sumario de un domingo y el BOE responde que no existe
- **THEN** el día queda anotado como leído sin documentos y no se registra ningún error

#### Scenario: Robot parado varios días
- **WHEN** el último día leído es de hace 4 días
- **THEN** la ejecución lee los 4 días siguientes, hasta hoy

### Requirement: Unión con las convocatorias
Un documento SHALL unirse a una convocatoria solo con una clave segura, guardando el papel y la vía de cada unión:
- `bdns_identif`: el código BDNS que cita el documento coincide con el `codigo_bdns` de una convocatoria. Papel `extracto` para los anuncios de la sección V-B y `convocatoria` para los demás.
- `enlace_id`, `enlace_eli` o `cita`: el documento es el resultado de la búsqueda de bases de la convocatoria (papel `bases`).
- `referencia`: el documento modifica, corrige o deroga unas bases ya unidas a la convocatoria, o es modificado por un documento que la convocatoria cita (papel `modificacion`).

Un documento cuyo código BDNS aún no existe en las convocatorias SHALL quedarse guardado sin unir, y unirse en la primera ejecución en la que la convocatoria exista. Un documento MUST NOT unirse por parecido de título.

#### Scenario: Extracto que llega antes que la convocatoria
- **WHEN** el sumario de hoy trae un extracto con `BDNS(Identif.):945465` y esa convocatoria entra en la base mañana
- **THEN** el extracto se guarda hoy sin unir y queda unido como `extracto` en la ejecución de mañana

#### Scenario: Modificación publicada en el sumario
- **WHEN** el sumario trae una orden cuyas referencias anteriores dicen que modifica unas bases ya unidas a dos convocatorias
- **THEN** la orden queda unida a esas dos convocatorias como `modificacion` por la vía `referencia`

### Requirement: Ensayo sin escritura
Con `--ensayo CSV`, cada tarea SHALL abrir la base de ingesta en sesión de solo lectura, hacer las mismas consultas al BOE y escribir en el CSV, en lugar de en la base, una fila por convocatoria (bases) o por documento (sumario). Las columnas incluirán la vía, el resultado, el identificador, el papel, las materias y el número de caracteres y de artículos del texto. SHALL dejar además el texto de una muestra de documentos para leerlo a mano. En ensayo MUST NOT escribirse nada en la base ni registrarse errores.

#### Scenario: Ensayo de las bases
- **WHEN** se ejecuta la tarea de bases con `--ensayo bases.csv --limite 50`
- **THEN** existe `bases.csv` con una fila por convocatoria revisada, hay textos de muestra para leer y la base no cambia

### Requirement: BOE sin responder
Si el BOE no responde (error de red, 429 o 5xx tras los reintentos), la tarea SHALL escribir un `[AVISO]`, guardar lo ya obtenido, terminar con código 0 y no registrar error. Lo pendiente se recoge en la siguiente ejecución. Entre dos peticiones al BOE SHALL haber una pausa, y las peticiones MUST NOT llevar datos del usuario ni del proyecto.

#### Scenario: BOE caído a mitad de la ejecución
- **WHEN** el BOE deja de responder tras guardar 20 documentos
- **THEN** los 20 quedan guardados, la tarea avisa y termina con código 0, y los días o convocatorias pendientes se leen en la siguiente ejecución
