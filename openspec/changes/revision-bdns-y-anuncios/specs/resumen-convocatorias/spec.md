# Spec Delta

## MODIFIED Requirements

### Requirement: Objetivo de la convocatoria con su origen
Toda convocatoria resumida SHALL tener un `objetivo` (su finalidad, hasta 500 caracteres, en español) con `objetivo_origen`. Se genera en la misma llamada y se guarda a la vez que el título y el resumen.

Si el modelo cita alguno de los fragmentos de las bases que recibe (numerados `[F1]`, `[F2]`…), el origen SHALL ser `bases` y sus fuentes SHALL ser los fragmentos de `documento_chunks` citados, en el orden de la cita; las citas a fragmentos que no se le dieron SHALL descartarse. Si no hay fragmentos, o las bases no dicen la finalidad, el objetivo SHALL salir del título oficial y la finalidad de BDNS, con origen `bdns` y sin fuentes. `objetivo` y `objetivo_origen` SHALL estar vacíos o rellenos a la vez, y solo con `titulo`.

Cada fuente SHALL guardarse con una referencia al fragmento citado: al borrarse un fragmento, o su documento, su cita SHALL desaparecer con él. El objetivo, sus fuentes y su origen SHALL guardarse a la vez: MUST NOT quedar un objetivo con sus fuentes a medias.

Un objetivo que falta, o de origen `bdns` habiendo recibido fragmentos, SHALL registrarse como error `objetivo`. En cada ejecución, antes de las convocatorias nuevas, la tarea SHALL rehacer solo el objetivo de las ya resumidas:
- sin objetivo;
- con origen `bdns` que ahora tienen fragmentos;
- con origen `bases` que se han quedado sin ninguna fuente.

Lo SHALL hacer con la misma espera a los documentos. MUST NOT cambiar el título ni el resumen, ni sustituir un objetivo `bdns` por otro `bdns`. Una convocatoria con 3 o más errores `objetivo` pendientes MUST NOT volver a enviarse para su objetivo.

#### Scenario: Objetivo con cita
- **WHEN** el modelo devuelve un objetivo y cita el fragmento `[F2]`
- **THEN** se guarda el objetivo con origen `bases` y su fuente es el fragmento de `documento_chunks` que el modelo vio en segundo lugar

#### Scenario: Convocatoria sin bases
- **WHEN** se resume una convocatoria sin fragmentos de los bloques de entrada
- **THEN** tiene título, resumen y objetivo con origen `bdns`, sin fuentes

#### Scenario: Bases sin cita válida
- **WHEN** el modelo recibe fragmentos y devuelve un objetivo sin citas válidas
- **THEN** se guarda con origen `bdns` y se registra un error `objetivo`

#### Scenario: Las bases llegan después
- **WHEN** una convocatoria con objetivo `bdns` recibe fragmentos de sus bases y sus documentos están listos
- **THEN** la siguiente ejecución rehace su objetivo con origen `bases`, y el título y el resumen no cambian

#### Scenario: Se borra un documento citado
- **WHEN** se borra el único documento cuyos fragmentos cita el objetivo `bases` de una convocatoria
- **THEN** el objetivo se queda sin fuentes y la siguiente ejecución lo rehace, sin cambiar el título ni el resumen

#### Scenario: Se borra uno de varios documentos citados
- **WHEN** el objetivo cita fragmentos de dos documentos y se borra uno de ellos
- **THEN** desaparecen solo las citas del documento borrado y el objetivo no se rehace

### Requirement: Solo convocatorias nuevas, una sola vez
`python resumirConvocatorias.py --desde AAAA-MM-DD` SHALL resumir solo las convocatorias sin `titulo` que entraron en la base (`created_at`) en esa fecha o después. `--desde` SHALL ser obligatoria. Las convocatorias anteriores a esa fecha MUST NOT tocarse.

Una vez guardados, `titulo`, `resumen` y `resumen_version` MUST NOT sobrescribirse, salvo al rehacerlos porque cambiaron sus datos clave (requisito «Resumen al día con los datos clave»). En particular, MUST NOT escribirlos el UPSERT de la ingesta ni las actualizaciones de la convocatoria desde BDNS.

#### Scenario: Convocatoria anterior al corte
- **WHEN** se ejecuta con `--desde 2026-11-12` y una convocatoria sin título entró el 2026-11-10
- **THEN** no se resume

#### Scenario: Convocatoria de ayer
- **WHEN** se ejecuta con `--desde 2026-11-12` y una convocatoria sin título entró el 2026-11-12
- **THEN** se resume

#### Scenario: Ejecutar sin fecha de corte
- **WHEN** se ejecuta sin `--desde`
- **THEN** termina con un error de argumentos, sin llamar al modelo ni escribir en la base

#### Scenario: La convocatoria cambia en BDNS
- **WHEN** una convocatoria ya resumida se vuelve a cargar desde BDNS con otro presupuesto
- **THEN** la carga conserva su `titulo`, `resumen` y `resumen_version`, y es la siguiente ejecución del resumen la que los rehace

#### Scenario: Segunda ejecución
- **WHEN** se ejecuta la tarea dos veces seguidas con el mismo `--desde` y sin cambios en los datos de BDNS entre medias
- **THEN** la segunda no envía al modelo ninguna convocatoria que ya resumió la primera

## ADDED Requirements

### Requirement: Resumen al día con los datos clave
Cada convocatoria resumida SHALL guardar una huella de sus datos clave tal como los vio el modelo: presupuesto total, descripción (título oficial de BDNS), fechas y textos de inicio y fin de solicitud, y tipos de beneficiario.

En cada ejecución con escritura, antes de rehacer objetivos y de resumir convocatorias nuevas, la tarea SHALL rehacer en una sola llamada el título, el resumen, el objetivo y sus fuentes de las convocatorias resumidas cuya huella ya no coincide con sus datos clave actuales. Lo SHALL hacer con la misma espera a los documentos, la versión actual del prompt y dentro del mismo `--limite`.
- Un cambio en otros datos (estado de vigencia, regiones, sectores, órgano, documentos o anuncios) MUST NOT rehacer el resumen.
- Si la llamada falla, la convocatoria SHALL conservar su título, su resumen y su objetivo anteriores, y su huella anterior.
- Una convocatoria con 3 o más errores `resumen` pendientes MUST NOT volver a enviarse.

Las convocatorias resumidas que aún no tienen huella SHALL recibir la de sus datos actuales sin llamar al modelo. `--ensayo` MUST NOT escribir huellas.

#### Scenario: Cambia el presupuesto
- **WHEN** una convocatoria resumida pasa en BDNS de 100.000 € a 250.000 € de presupuesto
- **THEN** la siguiente ejecución rehace su título, su resumen y su objetivo con el presupuesto nuevo, y guarda la huella nueva

#### Scenario: Cambia solo el estado
- **WHEN** una convocatoria resumida pasa de `Abierta` a `Cerrada` sin otros cambios
- **THEN** no se vuelve a enviar al modelo

#### Scenario: Falla al rehacer
- **WHEN** al rehacer una convocatoria resumida el modelo devuelve una respuesta inválida
- **THEN** conserva su título y su resumen anteriores, se registra un error `resumen` y la siguiente ejecución lo vuelve a intentar

#### Scenario: Resumidas antes de la huella
- **WHEN** se ejecuta por primera vez con convocatorias resumidas sin huella
- **THEN** todas quedan con la huella de sus datos actuales y ninguna se envía al modelo por ese motivo
