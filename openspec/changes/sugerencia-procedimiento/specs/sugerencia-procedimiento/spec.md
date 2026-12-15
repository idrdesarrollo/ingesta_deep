# Spec Delta

## Purpose

Sugerir para cada convocatoria vigente, con un porcentaje de encaje por procedimiento, cuál de los procedimientos de tramitación del catálogo de la plataforma IDR le corresponde. La sugerencia se mantiene al día cuando cambian la convocatoria o el catálogo, para que el consultor no parta de cero al fijar el procedimiento.

## ADDED Requirements

### Requirement: Catálogo de procedimientos leído de la plataforma
La tarea SHALL leer los procedimientos candidatos de la base de datos de la plataforma en cada ejecución. Son los del grupo `subvenciones` que no están archivados, cada uno con su id, nombre, descripción y fases en orden (nombre, duración en días y responsable). Los procedimientos del grupo `fiscalidad` MUST NOT ofrecerse.

El acceso a la base de la plataforma SHALL ser de solo lectura, con credenciales propias leídas del entorno (nunca en el código ni en el registro). La tarea MUST NOT escribir en la base de la plataforma.

Si la base de la plataforma no responde, o el catálogo tiene menos de 2 procedimientos candidatos, la tarea SHALL avisar (`[AVISO]`), terminar con código 0 y no clasificar nada.

#### Scenario: Catálogo actual
- **WHEN** la plataforma tiene 12 procedimientos: 6 de `subvenciones` y 6 de `fiscalidad`
- **THEN** las opciones que se ofrecen al modelo son los 6 de `subvenciones`

#### Scenario: Procedimiento archivado
- **WHEN** un procedimiento de `subvenciones` tiene `archivado_en` relleno
- **THEN** no se ofrece al modelo

#### Scenario: Plataforma sin conexión
- **WHEN** la conexión a la base de la plataforma falla
- **THEN** la tarea escribe un `[AVISO]`, termina con código 0 y no llama al modelo

### Requirement: Porcentaje de encaje por procedimiento
Para cada convocatoria clasificada, la tarea SHALL guardar en la base de ingesta, en una fila por convocatoria:
- la probabilidad de cada procedimiento ofrecido (entre 0 y 1), identificado por su id de la plataforma;
- el procedimiento más probable y su probabilidad (la confianza);
- la huella de la entrada, la versión y el modelo con los que se calculó;
- los tokens y el coste de la petición.

Las probabilidades son un encaje relativo entre los procedimientos ofrecidos: SHALL sumar 1 (con tolerancia de 0,01). Una respuesta que no traiga probabilidad para todos los procedimientos ofrecidos, traiga ids que no se ofrecieron, valores fuera de [0, 1] o una suma fuera de tolerancia SHALL tratarse como fallo de esa convocatoria, y no se guardará nada para ella.

La entrada del modelo SHALL incluir, para la convocatoria:
- los metadatos de BDNS (título oficial, órgano, presupuesto, plazos, finalidad, instrumentos, tipos de beneficiario, sectores y regiones);
- el título, el resumen y el objetivo generados, si existen;
- el comienzo de los fragmentos de sus bases de los bloques `objeto`, `beneficiarios` y `cuantia`, si existen.

Para cada procedimiento, la entrada SHALL incluir su nombre, su descripción y sus fases. Una fecha de plazo con origen `calculada` MUST NOT pasarse como fecha: se pasa el texto original del plazo.

#### Scenario: Convocatoria del CDTI
- **WHEN** se clasifica una convocatoria cuyo órgano es el Centro para el Desarrollo Tecnológico y la Innovación
- **THEN** se guarda una fila con la probabilidad de cada uno de los procedimientos ofrecidos, que suman 1, y el más probable con su confianza

#### Scenario: Respuesta incompleta
- **WHEN** el modelo devuelve probabilidades para 5 de los 6 procedimientos ofrecidos
- **THEN** no se guarda sugerencia para esa convocatoria y se registra un error `procedimiento`

#### Scenario: El modelo no responde a la pregunta
- **WHEN** la respuesta no trae la pregunta, o la trae como `refusal` o con un tipo distinto de `choice`
- **THEN** no se guarda sugerencia para esa convocatoria y se registra un error `procedimiento`

### Requirement: Qué convocatorias se clasifican y cuándo se rehacen
En cada ejecución, la tarea SHALL considerar las convocatorias cuyo `estado_vigencia` no es `Cerrada`. Una convocatoria se clasifica si no tiene sugerencia o si la huella de su entrada actual no coincide con la guardada.

La huella SHALL cubrir todo lo que ve el modelo: la entrada de la convocatoria, las opciones del catálogo (ids, nombres, descripciones y fases), el modelo y la versión. Por tanto, cambiar un dato de la convocatoria, su resumen o sus fragmentos, o el detalle de cualquier procedimiento candidato, hace que se vuelva a clasificar.

Una convocatoria `Cerrada` MUST NOT clasificarse ni rehacerse, y SHALL conservar la última sugerencia que tuviera. Una convocatoria con 3 o más errores `procedimiento` pendientes MUST NOT volver a enviarse.

`--limite N` SHALL limitar a N las convocatorias enviadas al modelo en la ejecución, empezando por las que no tienen sugerencia. `--codigo X` SHALL clasificar solo la convocatoria con ese `codigo_bdns`, esté o no cerrada, aunque su huella no haya cambiado.

#### Scenario: Sin cambios
- **WHEN** una convocatoria abierta ya tiene sugerencia y ni ella ni el catálogo han cambiado
- **THEN** no se envía al modelo

#### Scenario: IDR mejora el detalle de un procedimiento
- **WHEN** se cambia la descripción o las fases de un procedimiento candidato en la plataforma
- **THEN** en la siguiente ejecución se vuelven a clasificar las convocatorias no cerradas, dentro del `--limite`

#### Scenario: Convocatoria que se cierra
- **WHEN** una convocatoria con sugerencia pasa a `Cerrada`
- **THEN** conserva su sugerencia y no se vuelve a enviar al modelo

#### Scenario: Llegan las bases
- **WHEN** una convocatoria clasificada solo con metadatos recibe fragmentos de sus bases
- **THEN** su huella cambia y se vuelve a clasificar

### Requirement: Fallos del servicio y de la configuración
Configuración no válida (falta `OPENROUTER_API_KEY` o las credenciales de la plataforma, o `LLM_PROVEEDOR=simulado`): la tarea SHALL terminar con código 2 sin llamar al modelo.

OpenRouter no responde (error de red, 429 o 5xx tras reintentar): la tarea SHALL dejar de enviar convocatorias, avisar (`[AVISO]`) y terminar con código 0, sin registrar errores por ello. Lo pendiente se recoge en la ejecución siguiente.

Clave rechazada o sin crédito (401, 402 o 403): la tarea SHALL parar con `[ERROR]` y código 1.

La clave MUST NOT aparecer en la salida, en los errores registrados ni en el CSV del ensayo.

#### Scenario: OpenRouter caído
- **WHEN** la Decisions API devuelve 503 en todos los reintentos
- **THEN** la tarea escribe un `[AVISO]`, termina con código 0 y no registra errores `procedimiento`

#### Scenario: Sin crédito
- **WHEN** la Decisions API devuelve 402
- **THEN** la tarea escribe un `[ERROR]` y termina con código 1

### Requirement: Ensayo sin escritura
Con `--ensayo CSV`, la tarea SHALL abrir la base de ingesta en sesión de solo lectura y escribir en el CSV, por cada convocatoria, lo que guardaría:
- su `codigo_bdns` y su descripción;
- el procedimiento más probable y su confianza;
- la probabilidad de cada procedimiento, por nombre.

En modo ensayo MUST NOT escribir en ninguna base, tampoco errores. Sí llama al modelo, con su coste.

#### Scenario: Ensayo
- **WHEN** se ejecuta con `--ensayo salida.csv --limite 20`
- **THEN** el CSV tiene una fila por convocatoria clasificada y la base de ingesta no cambia

### Requirement: Paso del proceso diario
`ejecutar_ingesta.bat` SHALL ejecutar la tarea después del resumen de convocatorias y antes de la estandarización, con un límite de convocatorias por ejecución. Un código distinto de 0 SHALL detener el proceso, como en los demás pasos.

#### Scenario: Orden del proceso
- **WHEN** se ejecuta `ejecutar_ingesta.bat`
- **THEN** la sugerencia de procedimiento corre después de `resumirConvocatorias.py` y antes de `estandarizarConvocatorias.py`
