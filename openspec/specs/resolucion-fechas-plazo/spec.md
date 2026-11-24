# resolucion-fechas-plazo Specification

## Purpose
Estimar la fecha de inicio, la fecha de fin y el estado de vigencia de cada convocatoria cuando BDNS solo da el plazo de solicitud en texto libre (castellano, catalán o gallego), y corregir las fechas ya guardadas cuando mejora la estimación.

## Requirements

### Requirement: La fecha de BDNS manda
Si BDNS da `fechaInicioSolicitud` o `fechaFinSolicitud`, esa fecha SHALL guardarse tal cual, y el texto libre del mismo campo MUST NOT usarse. El texto solo SHALL usarse para el campo que BDNS deja vacío.

Un texto MUST NOT usarse para estimar en estos casos:
- está vacío o es igual a la descripción de la convocatoria;
- dice que no hay plazo («No procede», «Sin plazo de solicitud», «N/A»…);
- se refiere a un hecho que no es una fecha del plazo (firma del convenio, aprobación del presupuesto, resolución de concesión…) y no trae una fecha explícita.

Si el texto trae una fecha explícita, SHALL usarse aunque mencione otro hecho («Hasta el 31/12/2026 o hasta agotar el presupuesto»).

#### Scenario: Fecha explícita con «hasta agotar el presupuesto»
- **WHEN** BDNS no da fecha de fin y `textFin = "Hasta el 31/12/2026 o hasta agotar el presupuesto consignado en la convocatoria"`
- **THEN** la fecha de fin es 2026-12-31

#### Scenario: Otro hecho sin fecha
- **WHEN** BDNS no da fecha de fin y `textFin = "Hasta agotar el crédito disponible en la partida presupuestaria"`
- **THEN** la fecha de fin queda vacía

#### Scenario: Fecha de fin de BDNS
- **WHEN** BDNS da `fechaFinSolicitud = 2026-12-01` y `textFin = "15 días hábiles desde la publicación"`
- **THEN** la fecha de fin es 2026-12-01

#### Scenario: Texto sin plazo
- **WHEN** BDNS no da fecha de fin y `textFin = "SIN PLAZO DE PRESENTACION DE SOLICITUDES"`
- **THEN** la fecha de fin queda vacía

### Requirement: Origen de cada fecha
Cada fecha de inicio y de fin guardada SHALL llevar su origen, en `fecha_inicio_origen` y `fecha_fin_origen`:
- `bdns`: la dio BDNS en su campo estructurado;
- `texto`: estaba escrita tal cual en el texto libre («Hasta el 31/12/2026»);
- `calculada`: sale de una duración, un ordinal o la regla «día siguiente», contada desde otra fecha.

Si la fecha está vacía, su origen SHALL estar vacío. Una fecha de origen `bdns` MUST NOT sustituirse por una calculada ni por una del texto.

#### Scenario: Las dos fechas de BDNS
- **WHEN** BDNS da `fechaInicioSolicitud = 2026-11-12` y `fechaFinSolicitud = 2026-12-01`
- **THEN** las dos fechas se guardan tal cual, con origen `bdns`, aunque los textos digan otra cosa

#### Scenario: Solo el inicio de BDNS
- **WHEN** BDNS da `fechaInicioSolicitud = 2026-11-20`, no da fecha de fin y `textFin = "15 días hábiles"`
- **THEN** el inicio es 2026-11-20 con origen `bdns`, y el fin 2026-12-11 con origen `calculada`

#### Scenario: Fecha escrita en el texto
- **WHEN** BDNS no da fecha de fin y `textFin = "Hasta el 31/12/2026 o hasta agotar el presupuesto"`
- **THEN** la fecha de fin es 2026-12-31 con origen `texto`

#### Scenario: Sin fecha
- **WHEN** BDNS no da fecha de fin y el texto no permite estimarla
- **THEN** la fecha de fin y su origen quedan vacíos

### Requirement: Duraciones en cifras, en letra y mixtas
Una duración del texto libre SHALL reconocerse en estas formas:
- **En cifras** («15 días»), **en letra** («quince días») o **mixta**, con la cifra entre paréntesis antes o después de la unidad («Quince (15) días», «Diez días (10)»).
- **Lenguas:** castellano, catalán o gallego, sin distinguir mayúsculas ni tildes.
- **Números en letra:** del uno al treinta y las decenas hasta noventa, en las tres lenguas («quince», «veinte», «veinticinco», «quinze», «vint», «vint-i-cinc», «dez», «vinte»…).
- **Unidades:**
  - **días:** «días», «dias», «dies», «día», o el número seguido directamente de «hábiles» o «naturales» («10 hábiles»);
  - **meses:** «mes», «meses», «mesos»;
  - **años:** «año», «any», «ano», que cuentan como 12 meses.
- **Días hábiles y naturales:**
  - los días son naturales salvo que el texto diga «hábiles» («hàbils», «hábiles»);
  - N días hábiles SHALL contar como N × 1,4 días naturales, redondeado hacia abajo;
  - los meses SHALL sumarse como meses de calendario, y el día se ajusta al último del mes cuando no existe.

#### Scenario: Número en letra en castellano
- **WHEN** la recepción es 2026-11-11, BDNS no da fecha de fin y `textFin = "QUINCE días hábiles desde el siguiente a la publicación en BOP"`
- **THEN** la fecha de fin es 2026-12-02 (11 de noviembre + 21 días)

#### Scenario: Forma mixta
- **WHEN** la recepción es 2026-11-11 y `textFin = "Cinco (5) días hábiles desde la publicación en el BOB"`
- **THEN** la fecha de fin es 2026-11-18 (11 de noviembre + 7 días)

#### Scenario: Catalán
- **WHEN** la recepción es 2026-11-11 y `textFin = "20 dies hàbils a comptar des de l'endemà de la publicació de la convocatòria al BOPB"`
- **THEN** la fecha de fin es 2026-12-09 (11 de noviembre + 28 días)

#### Scenario: Gallego
- **WHEN** la recepción es 2026-11-11 y `textFin = "Vinte días naturais desde a publicación no BOP"`
- **THEN** la fecha de fin es 2026-12-01

#### Scenario: Meses
- **WHEN** la recepción es 2026-10-31 y `textFin = "Un mes a contar desde el día siguiente a la publicación"`
- **THEN** la fecha de fin es 2026-11-30

### Requirement: Desde cuándo se cuenta la duración
La fecha estimada SHALL ser una fecha base más la duración. La base depende de la referencia del texto:
- **Publicación** (del extracto, del anuncio, de la convocatoria, en el boletín o diario oficial), con o sin «día siguiente», «desde el siguiente», «tras» o «posteriores a»: la fecha de recepción en BDNS.
- **Inicio** («desde el inicio», «a partir de la fecha de inicio»): la fecha de inicio. Si no la hay, no se estima.
- **Sin referencia** («15 días hábiles», «Un mes», «El plazo será de quince (15) días»): la fecha de inicio si la hay; si no, la fecha de recepción.
- **Otro hecho** (notificación, finalización o celebración de una actividad, matrícula…): MUST NOT estimarse.

La fecha de inicio SHALL estimarse desde su propio texto cuando BDNS no la da, con estas reglas:
- **Duración que hay que esperar** («Transcurridos 5 días hábiles desde…», «tras 10 días naturales…», «Pasados…», «Un día después de…»): la base es la fecha de recepción.
- **Cualquier otra duración** («15 días hábiles a partir del día siguiente a la publicación»): es la longitud de todo el plazo, no un retraso del inicio. MUST NOT usarse para el inicio, que se resuelve con las reglas sin duración («día siguiente» o nada).

#### Scenario: Inicio tras una espera
- **WHEN** la recepción es 2026-11-11 y `textInicio = "A las 09:00h, transcurridos 5 días hábiles desde el día siguiente a la publicación en el DOGV"`
- **THEN** la fecha de inicio es 2026-11-18

#### Scenario: Plazo completo escrito en el inicio
- **WHEN** la recepción es 2026-11-11 y `textInicio = "10 días hábiles a partir del día siguiente a su publicación en BOP"`
- **THEN** la fecha de inicio es 2026-11-12 (día siguiente), no 2026-11-25

#### Scenario: Plazo completo en el inicio sin «día siguiente»
- **WHEN** `textInicio = "15 DÍAS HABILES A PARTIR DE LA PUBLICACIÓN EN EL BOPA"`
- **THEN** la fecha de inicio queda vacía

#### Scenario: Duración contada desde el inicio
- **WHEN** la fecha de inicio es 2026-11-12 y `textFin = "Treinta días hábiles desde el inicio"`
- **THEN** la fecha de fin es 2026-12-24 (12 de noviembre + 42 días)

#### Scenario: Duración sin referencia con fecha de inicio
- **WHEN** la recepción es 2026-11-11, `textInicio = "Día siguiente a la publicación en el DOE"` y `textFin = "15 días hábiles"`
- **THEN** la fecha de inicio es 2026-11-12 y la fecha de fin es 2026-12-03 (12 de noviembre + 21 días)

#### Scenario: Duración sin referencia y sin fecha de inicio
- **WHEN** la recepción es 2026-11-11, no hay fecha de inicio y `textFin = "Quince (15) días naturales"`
- **THEN** la fecha de fin es 2026-11-26

#### Scenario: Duración contada desde otro hecho
- **WHEN** `textFin = "10 días hábiles desde la notificación de la resolución"`
- **THEN** la fecha de fin queda vacía

### Requirement: Ordinales
Un texto que fije el fin como el N-ésimo día SHALL tratarse como una duración de N días, con las mismas reglas de base y de días hábiles. Las formas reconocidas:
- en cifras: «15º día», «20º dia»;
- en letra: «décimo», «decimoquinto», «décimo quinto», «vigésimo», «trigésimo»;
- en catalán: «desè», «quinzè», «vintè».

#### Scenario: Ordinal en letra
- **WHEN** la recepción es 2026-11-11 y `textFin = "Décimo día hábil contado a partir del día siguiente a la publicación del extracto de convocatoria"`
- **THEN** la fecha de fin es 2026-11-25 (11 de noviembre + 14 días)

#### Scenario: Ordinal en cifras
- **WHEN** la recepción es 2026-11-11 y `textFin = "15º día hábil desde la publicación del extracto de la convocatoria en BOP"`
- **THEN** la fecha de fin es 2026-12-02

### Requirement: «Día siguiente» no es una fecha de fin si hay duración
La regla «día siguiente a la publicación» (fin = recepción + 1 día) SHALL aplicarse solo a los textos sin duración ni ordinal. Si el texto da una duración, MUST NOT aplicarse, aunque no se pueda estimar con ella (por ejemplo, porque se cuenta desde otro hecho).

#### Scenario: Duración con «día siguiente»
- **WHEN** la recepción es 2026-11-11 y `textFin = "10 días hábiles a contar desde el día siguiente al de la publicación en el BORM"`
- **THEN** la fecha de fin es 2026-11-25, no 2026-11-12

#### Scenario: Duración no estimable con «día siguiente»
- **WHEN** `textFin = "15 días hábiles desde el día siguiente a la notificación"`
- **THEN** la fecha de fin queda vacía

### Requirement: Fechas explícitas en el texto
Una fecha escrita en el texto SHALL reconocerse en estas formas:
- `DD/MM/AAAA`, con «/», «-» o «.» como separador;
- `AAAA-MM-DD`, con o sin hora detrás;
- «D de mes de AAAA», con los meses en castellano (también «setiembre»), en catalán y en gallego («xaneiro», «febreiro», «maio», «xuño», «xullo», «setembro», «outubro», «novembro», «decembro»…).

Si la fecha no existe («31 de septiembre de 2026», «18/0/2026»), MUST NOT estimarse ninguna.

#### Scenario: Formato ISO con hora
- **WHEN** `textFin = "2026-10-02 00:00:00"`
- **THEN** la fecha de fin es 2026-10-02

#### Scenario: Mes en gallego
- **WHEN** `textFin = "1 de outubro de 2026"`
- **THEN** la fecha de fin es 2026-10-01

#### Scenario: Fecha imposible
- **WHEN** `textFin = "Hasta 31 de septiembre de 2026"`
- **THEN** la fecha de fin queda vacía

### Requirement: Estado de vigencia
El estado SHALL calcularse por día, con las fechas resultantes y la fecha de hoy:
- `Pendiente` si hay fecha de fin y hoy es anterior a la fecha de inicio;
- `Abierta` si hay fecha de fin y hoy es como mucho la fecha de fin (el último día del plazo sigue abierta);
- `Cerrada` si hoy es posterior a la fecha de fin;
- `Indefinida` si no hay fecha de fin y BDNS marca la convocatoria como abierta;
- `SinDatos` en el resto de casos.

#### Scenario: Último día del plazo
- **WHEN** la fecha de fin es 2026-12-02 y hoy es 2026-12-02
- **THEN** el estado es `Abierta`

#### Scenario: Plazo en letra recibido ayer
- **WHEN** hoy es 2026-11-12, la recepción es 2026-11-11 y `textFin = "QUINCE días hábiles desde el siguiente a la publicación en BOP"`
- **THEN** el estado es `Abierta`, no `Cerrada`

### Requirement: Recálculo de las fechas ya guardadas
Una tarea de una vez SHALL recalcular, con las reglas anteriores, las convocatorias guardadas con el fallo. Son candidatas, si tienen `text_fin`:
- las que tienen la fecha de fin vacía: BDNS no la daba, así que cualquier estimación nueva es segura;
- las que tienen la fecha de fin igual a la fecha de recepción + 1 día y una duración o un ordinal en `text_fin`.

Una convocatoria cuya fecha de fin tiene origen `bdns` MUST NOT ser candidata.

El recálculo SHALL:
- usar los textos, la fecha de recepción y la fecha de inicio ya guardados, sin pedir nada a BDNS;
- tratar la fecha de fin guardada como ausente;
- conservar la fecha de inicio guardada si no está vacía, con su origen;
- poner el origen de las fechas de TODAS las convocatorias que aún no lo tengan. Sin pedir nada a BDNS, una fecha guardada es `calculada` (o `texto`, si estaba escrita en el texto) cuando coincide con la que el analizador anterior o el actual sacan solo de los textos, y `bdns` en otro caso;
- actualizar solo `fecha_fin_solicitud`, `fecha_inicio_solicitud`, `fecha_inicio_origen`, `fecha_fin_origen` y `estado_vigencia`, y solo en las convocatorias en las que cambia alguno.

MUST NOT tocar otros campos ni otras tablas, salvo `errores_procesamiento` para registrar los fallos.

En modo ensayo, el recálculo MUST NOT escribir en la base. SHALL dejar un CSV con cada candidata:
- `codigo_bdns` y textos;
- fechas y estado antes y después;
- si cambia.

#### Scenario: Convocatoria cerrada por el fallo
- **WHEN** una convocatoria recibida el 2026-11-11 tiene `text_fin = "Quince días hábiles desde el día siguiente a la publicación del extracto en el BOPZ"`, fecha de fin 2026-11-12, estado `Cerrada`, y el recálculo se ejecuta el 2026-11-13
- **THEN** su fecha de fin pasa a 2026-12-02 y su estado a `Abierta`

#### Scenario: Convocatoria sin datos por el fallo
- **WHEN** una convocatoria tiene `text_fin = "15 Dies Hàbils"`, fecha de fin vacía y estado `SinDatos`
- **THEN** recibe una fecha de fin estimada y el estado que le corresponda

#### Scenario: Fecha de fin que no es del fallo
- **WHEN** una convocatoria tiene fecha de fin 2026-12-15, distinta de recepción + 1, y `text_fin = "15 días hábiles"`
- **THEN** el recálculo no la toca

#### Scenario: Origen de una fecha de BDNS ya guardada
- **WHEN** una convocatoria tiene fecha de fin 2026-12-15, `text_fin = "15 días hábiles desde la publicación"`, recepción 2026-11-11 y el origen vacío
- **THEN** la fecha de fin no cambia y su origen pasa a `bdns`, porque no coincide con la calculada desde el texto (2026-12-02)

#### Scenario: Origen de una fecha calculada ya guardada
- **WHEN** una convocatoria recibida el 2026-11-11 tiene fecha de inicio 2026-11-12, `text_inicio = "Día siguiente a la publicación"` y el origen vacío
- **THEN** la fecha de inicio no cambia y su origen pasa a `calculada`

#### Scenario: Ensayo
- **WHEN** se ejecuta el recálculo en modo ensayo
- **THEN** se escribe el CSV con todas las candidatas y la base no cambia
