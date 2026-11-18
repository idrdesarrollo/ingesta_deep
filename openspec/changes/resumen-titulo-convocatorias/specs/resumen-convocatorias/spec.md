# Spec Delta

## Purpose

Dar a cada convocatoria nueva un título corto y legible y un resumen de 2–3 frases para el listado del dashboard, generados una sola vez con un LLM local a partir de lo que ya guardamos de ella, sin tocar la ingesta ni las convocatorias anteriores.

## ADDED Requirements

### Requirement: Título y resumen de la convocatoria
Cada convocatoria SHALL poder guardar un `titulo`, un `resumen` y la `resumen_version` con la que se generaron. Los tres SHALL estar vacíos a la vez o rellenos a la vez.
- `titulo`: texto de 1 a 90 caracteres, en español, que dice qué se subvenciona y para quién. No repite fórmulas administrativas del tipo "Extracto de la Orden de…".
- `resumen`: de 2 a 3 frases en español y lenguaje llano, sobre qué se subvenciona, quién puede pedirlo y, si se conocen, cuánto y hasta cuándo.
- `resumen_version`: identifica el prompt y el modelo que los generaron.

El título y el resumen SHALL estar en español aunque la convocatoria esté en catalán, gallego o euskera. MUST NOT contener datos que no estén en la información de entrada: si no se conoce la cuantía o el plazo, no se menciona. Una fecha de plazo con origen `calculada` (`fecha_inicio_origen`/`fecha_fin_origen`, cambio `fechas-plazos-en-texto`) es una estimación: MUST NOT pasarse al modelo como fecha; en su lugar SHALL pasarse el texto original del plazo (`text_inicio`/`text_fin`).

#### Scenario: Convocatoria resumida
- **WHEN** se resume una convocatoria cuyo título oficial es "Extracto de la Resolución de 3 de noviembre de 2026 por la que se convocan ayudas para la digitalización del pequeño comercio"
- **THEN** su `titulo` tiene como mucho 90 caracteres, no empieza por "Extracto de la Resolución" y `resumen` y `resumen_version` quedan rellenos

#### Scenario: Convocatoria en catalán
- **WHEN** el título oficial y los fragmentos de una convocatoria están en catalán
- **THEN** su `titulo` y su `resumen` están en español

#### Scenario: Título demasiado largo
- **WHEN** el modelo devuelve un título de 120 caracteres
- **THEN** se guarda recortado a 90 caracteres como mucho, sin cortar una palabra

### Requirement: Objetivo de la convocatoria con sus fuentes
Cada convocatoria SHALL poder guardar un `objetivo` (la finalidad de la convocatoria según sus bases, hasta 500 caracteres, en español) y `objetivo_fuentes` (los ids de `documento_chunks` que lo justifican). Se generan en la misma llamada y el mismo UPDATE que el título y el resumen, una sola vez.

El objetivo SHALL salir solo de los fragmentos de las bases que recibe el modelo, numerados `[F1]`, `[F2]`…, y el modelo SHALL citar los que lo justifican. Las citas a fragmentos que no se le dieron SHALL descartarse. Si la convocatoria no tiene fragmentos, o el modelo no da ninguna cita válida, `objetivo` y `objetivo_fuentes` SHALL quedar NULL. MUST NOT deducirse del título oficial ni de los metadatos de BDNS. Los dos SHALL estar vacíos a la vez o rellenos a la vez, y solo con `titulo`.

#### Scenario: Objetivo con cita
- **WHEN** el modelo devuelve un objetivo y cita el fragmento `[F2]`
- **THEN** se guarda el objetivo y `objetivo_fuentes` contiene el id de `documento_chunks` del segundo fragmento que vio el modelo

#### Scenario: Objetivo sin cita válida
- **WHEN** el modelo devuelve un objetivo sin citas, o solo con citas a fragmentos que no se le dieron
- **THEN** se guardan el título y el resumen, y `objetivo` y `objetivo_fuentes` quedan NULL

#### Scenario: Convocatoria sin bases
- **WHEN** se resume una convocatoria sin fragmentos de los bloques de entrada
- **THEN** tiene título y resumen, y `objetivo` queda NULL

### Requirement: Información de entrada
El título y el resumen SHALL generarse a partir de:
- los metadatos de la convocatoria: título oficial, órgano convocante, presupuesto total, fechas y textos de inicio y fin de solicitud, vigencia, finalidad y nombres de beneficiarios, sectores, regiones e instrumentos;
- el comienzo de sus fragmentos de documentos clasificados en los bloques `objeto`, `beneficiarios` y `cuantia`, con un tope de texto por bloque.

Si la convocatoria no tiene fragmentos de esos bloques, SHALL generarse solo con los metadatos.

#### Scenario: Con fragmentos
- **WHEN** una convocatoria tiene fragmentos de los bloques `objeto` y `cuantia`
- **THEN** el modelo recibe sus metadatos y el texto de esos fragmentos, y no recibe los de otros bloques como `justificacion`

#### Scenario: Sin documentos
- **WHEN** una convocatoria cerrada no tiene documentos
- **THEN** se resume solo con sus metadatos

### Requirement: Solo convocatorias nuevas, una sola vez
`python resumirConvocatorias.py --desde AAAA-MM-DD` SHALL resumir solo las convocatorias sin `titulo` que entraron en la base (`created_at`) en esa fecha o después. `--desde` SHALL ser obligatoria. Las convocatorias anteriores a esa fecha MUST NOT tocarse.

Una vez guardados, `titulo`, `resumen` y `resumen_version` MUST NOT sobrescribirse: ni esta tarea, ni el UPSERT de la ingesta, ni las actualizaciones posteriores de la convocatoria desde BDNS.

#### Scenario: Convocatoria anterior al corte
- **WHEN** se ejecuta con `--desde 2026-11-12` y una convocatoria sin título entró el 2026-11-10
- **THEN** no se resume

#### Scenario: Convocatoria de ayer
- **WHEN** se ejecuta con `--desde 2026-11-12` y una convocatoria sin título entró el 2026-11-12
- **THEN** se resume

#### Scenario: Ejecutar sin fecha de corte
- **WHEN** se ejecuta sin `--desde`
- **THEN** termina con un error de argumentos, sin conectarse a Ollama ni escribir en la base

#### Scenario: La convocatoria cambia en BDNS
- **WHEN** una convocatoria ya resumida se vuelve a cargar desde BDNS con otro presupuesto
- **THEN** conserva su `titulo`, `resumen` y `resumen_version`

#### Scenario: Segunda ejecución
- **WHEN** se ejecuta la tarea dos veces seguidas con el mismo `--desde`
- **THEN** la segunda no envía al modelo ninguna convocatoria que ya resumió la primera

### Requirement: Espera a los documentos
Una convocatoria `Abierta` SHALL resumirse cuando:
- todos sus documentos con url tienen fragmentos o algún error `documento` registrado;
- y ninguno de sus fragmentos está pendiente de bloque.

Si no se cumple, SHALL esperar a una ejecución posterior, como mucho 2 días desde que entró en la base. Pasado ese plazo SHALL resumirse con la información que haya. Las convocatorias que no están `Abierta` SHALL resumirse sin esperar, porque la ingesta no procesa sus documentos.

#### Scenario: Documentos aún sin ingerir
- **WHEN** una convocatoria `Abierta` entró hoy y tiene un documento sin fragmentos y sin errores
- **THEN** no se resume en esta ejecución

#### Scenario: Fragmentos sin bloque
- **WHEN** una convocatoria `Abierta` tiene fragmentos con el bloque pendiente
- **THEN** no se resume hasta que se clasifiquen o pasen 2 días desde que entró

#### Scenario: Plazo de espera cumplido
- **WHEN** una convocatoria `Abierta` entró hace 3 días y sus documentos siguen sin fragmentos
- **THEN** se resume con sus metadatos

### Requirement: Fallos y Ollama no disponible
Si Ollama no responde o no tiene el modelo configurado, la tarea SHALL avisar por su salida, no registrar errores, no escribir nada y terminar con código 0. Las convocatorias pendientes se recogen en la siguiente ejecución. Si Ollama deja de responder a mitad, SHALL guardarse lo ya resumido y parar con código 0.

Si falla una convocatoria (respuesta no válida, título o resumen vacíos, error HTTP), SHALL registrarse un error con `etapa = 'resumen'` y la tarea SHALL seguir con la siguiente. Una convocatoria con 3 o más errores `resumen` pendientes MUST NOT volver a enviarse al modelo.

#### Scenario: Ollama apagado
- **WHEN** se ejecuta la tarea con Ollama apagado
- **THEN** imprime un aviso, termina con código 0 y ninguna convocatoria cambia

#### Scenario: Respuesta vacía
- **WHEN** el modelo devuelve un resumen vacío para una convocatoria
- **THEN** la convocatoria sigue sin `titulo`, se registra un error `resumen` y se resumen las demás

#### Scenario: Tope de intentos
- **WHEN** una convocatoria tiene 3 errores `resumen` pendientes
- **THEN** no se envía al modelo

### Requirement: Ensayo sin escribir
Con `--ensayo <CSV>`, la tarea SHALL escribir en el CSV, por cada convocatoria que resumiría, su código BDNS, el título oficial, el `titulo`, el `resumen` y la versión. MUST NOT escribir en la base, tampoco errores.

#### Scenario: Ensayo
- **WHEN** se ejecuta con `--ensayo prueba.csv --limite 20`
- **THEN** `prueba.csv` tiene hasta 20 filas y ninguna convocatoria de la base cambia

### Requirement: Paso diario de la ingesta
`ejecutar_ingesta.bat` SHALL ejecutar la tarea después de la clasificación de fragmentos por bloque y antes de la estandarización, con la fecha de corte y un tope de convocatorias por ejecución configurables. Si la tarea termina con un código distinto de 0, el proceso SHALL detenerse como en el resto de pasos.

#### Scenario: Orden del proceso
- **WHEN** se ejecuta `ejecutar_ingesta.bat`
- **THEN** el resumen de convocatorias se ejecuta tras `clasificarBloques.py` y antes de `estandarizarConvocatorias.py`
