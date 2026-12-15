# revision-convocatorias-bdns Specification

## Purpose
Mantener al día las convocatorias ya guardadas volviendo a pedirlas a BDNS con una cadencia según su estado, para recoger las correcciones y los datos que BDNS publica después (fechas de plazo, bases reguladoras, anuncios) sin rehacer el trabajo de las que no han cambiado.

## Requirements

### Requirement: Selección por cadencia de estado
`python updateInfo.py` SHALL seleccionar las convocatorias guardadas que tocan revisar hoy, según su `estado_vigencia` y la fecha de su última revisión (`revisada_at`):

| Grupo | Convocatorias | Toca revisar si la última revisión fue |
|---|---|---|
| 1 | `Abierta`, `Pendiente` | antes de hoy |
| 2 | `Indefinida`, `SinDatos`, y `Cerrada` con `fecha_fin_solicitud` en los últimos 90 días y `fecha_fin_origen` `calculada` o `texto` | hace 7 días o más |
| 3 | el resto de `Cerrada` (fin dado por BDNS, fin de plazo anterior o sin fecha de fin) | hace 30 días o más |

Una convocatoria sin revisión anotada SHALL tocar revisar siempre. La selección SHALL ordenarse por grupo y, dentro de cada grupo, por la revisión más antigua primero (las nunca revisadas antes que ninguna).

#### Scenario: Abierta revisada ayer
- **WHEN** una convocatoria `Abierta` se revisó ayer
- **THEN** se selecciona hoy

#### Scenario: SinDatos revisada hace 3 días
- **WHEN** una convocatoria `SinDatos` se revisó hace 3 días
- **THEN** no se selecciona hoy, y sí cuando hayan pasado 7 días desde esa revisión

#### Scenario: Cerrada reciente con fin calculado
- **WHEN** una convocatoria `Cerrada` con fin de plazo hace 20 días y `fecha_fin_origen = 'calculada'` se revisó hace 8 días
- **THEN** se selecciona hoy

#### Scenario: Cerrada reciente con fin de BDNS
- **WHEN** una convocatoria `Cerrada` con fin de plazo hace 20 días y `fecha_fin_origen = 'bdns'` se revisó hace 8 días
- **THEN** no se selecciona hasta que pasen 30 días desde esa revisión

#### Scenario: Cerrada antigua
- **WHEN** una convocatoria `Cerrada` con fin de plazo hace un año se revisó hace 10 días
- **THEN** no se selecciona hasta que pasen 30 días desde esa revisión

#### Scenario: Prioridad dentro del tope
- **WHEN** tocan revisar 900 convocatorias del grupo 1 y 3.000 del grupo 2 y el tope es 1.500
- **THEN** se revisan las 900 del grupo 1 y las 600 del grupo 2 con la revisión más antigua

### Requirement: Revisión de cada convocatoria seleccionada
Cada convocatoria seleccionada SHALL volver a pedirse a BDNS y guardarse por el mismo camino que la carga, con una pausa de 0,5 s entre cada dos peticiones a BDNS. La convocatoria SHALL marcarse `Cerrada` solo si BDNS responde que ya no existe o que no es canónica; con resultado `error` MUST NOT cambiar su `estado_vigencia`.

#### Scenario: BDNS añade la fecha de fin
- **WHEN** una convocatoria `SinDatos` se revisa y BDNS trae ahora `fechaFinSolicitud` dentro de plazo
- **THEN** la convocatoria guarda esa fecha y pasa a `Abierta`

#### Scenario: Ya no existe en BDNS
- **WHEN** BDNS responde 204 a una convocatoria `Abierta` revisada
- **THEN** pasa a `Cerrada` y no se registra ningún error

### Requirement: Opciones de la revisión
`updateInfo.py` SHALL admitir:
- `--limite <N>`: máximo de convocatorias revisadas por ejecución (por defecto 2.000);
- `--codigo <codigo_bdns>`: revisa solo esa convocatoria, toque o no por cadencia;
- `--dry-run`: lista cuántas convocatorias tocan por grupo y cuáles se revisarían con el tope, sin peticiones a BDNS y sin escribir en la base de datos.

#### Scenario: Simulación
- **WHEN** se ejecuta `python updateInfo.py --dry-run`
- **THEN** se imprime el recuento por grupo y la lista que se revisaría, BDNS no recibe peticiones y la base de datos no cambia

#### Scenario: Una sola convocatoria
- **WHEN** se ejecuta `python updateInfo.py --codigo 934425` y esa convocatoria se revisó hoy
- **THEN** se vuelve a pedir a BDNS igualmente

### Requirement: Anotación de la revisión
Toda convocatoria guardada que una tarea de carga pide a BDNS SHALL quedar con `revisada_at` igual a la fecha y hora de esa petición, sea cual sea el resultado (`ok`, `no_existe`, `no_canonica` o `error`). Los reintentos de las que fallan son cosa de `reprocesarErrores.py`, no de la cadencia de revisión.

#### Scenario: Revisión con error de BDNS
- **WHEN** al revisar una convocatoria BDNS responde 500
- **THEN** su `revisada_at` se actualiza, se registra el error de `descarga` y la revisión no la vuelve a seleccionar hasta que le toque por su grupo

### Requirement: Revisión en la ingesta diaria
`ejecutar_ingesta.bat` SHALL ejecutar la revisión después de `convRecientes.py` y `reprocesarErrores.py` y antes de `updateConvoca.py`, con el tope configurable en una variable del propio `.bat`. Un fallo de la tarea de revisión SHALL detener los pasos siguientes, como cualquier otro paso.

#### Scenario: Orden de los pasos
- **WHEN** se ejecuta `ejecutar_ingesta.bat`
- **THEN** los pasos van en el orden `convRecientes`, `reprocesarErrores`, `updateInfo`, `updateConvoca`, `resolverHistorial`, ingesta de documentos, `clasificarBloques`, `resumirConvocatorias` y estandarización
