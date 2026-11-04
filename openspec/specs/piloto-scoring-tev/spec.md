# piloto-scoring-tev Specification

## Purpose

Medir, antes de tocar el pipeline, si un modelo local de decisión puntúa los criterios de scoring dependientes del texto mejor que el motor de reglas, comparando ambos contra el nivel que asigna un analista.

## Requirements

### Requirement: Ejecución del piloto
`python scripts/piloto_scoring_tev.py [--n <N>] [--semilla <texto>] [--modelo <nombre>] [--ollama-url <url>]`, ejecutado con el Python del `.venv`, SHALL tomar una muestra de convocatorias con scoring vigente y SHALL puntuarlas con el modelo indicado en un servidor Ollama. Por defecto: `--n 100`, `--modelo tev1:4b`, `--ollama-url http://localhost:11434`.

El piloto MUST NOT escribir en ninguna tabla ni modificar el esquema de la base de datos.

#### Scenario: Ejecución por defecto
- **WHEN** se ejecuta el script sin opciones, con Ollama y la base de datos disponibles
- **THEN** se puntúan hasta 100 convocatorias con `tev1:4b` y se escribe un CSV en `output/piloto_scoring_tev/`

#### Scenario: Solo lectura
- **WHEN** termina una ejecución del piloto
- **THEN** `scoring_results`, `convocatorias` y el resto de tablas no tienen ninguna fila nueva ni modificada

#### Scenario: Tamaño de muestra inválido
- **WHEN** se ejecuta con `--n 0`
- **THEN** el script termina con un error de argumentos sin conectarse a la base de datos ni a Ollama

### Requirement: Muestra estratificada y reproducible
La muestra SHALL repartirse por turnos entre los niveles actuales (`nivel_asignado`), de modo que los niveles escasos aporten todas sus convocatorias hasta llenar su turno. Dentro de cada nivel SHALL priorizar las convocatorias con ficha estandarizada en estado `ok`. Con la misma `--semilla` y los mismos datos, la muestra SHALL ser idéntica.

#### Scenario: Reparto entre niveles
- **WHEN** se pide `--n 9` y hay convocatorias vigentes en `descartar`, `oportunidad` y `revisar`
- **THEN** la muestra tiene 3 convocatorias de cada nivel

#### Scenario: Prioridad de la ficha
- **WHEN** un nivel tiene convocatorias con y sin ficha estandarizada `ok`
- **THEN** las que tienen ficha entran en la muestra antes que las que no

#### Scenario: Reproducibilidad
- **WHEN** se ejecuta dos veces con la misma semilla sobre los mismos datos
- **THEN** las dos ejecuciones puntúan las mismas convocatorias en el mismo orden

### Requirement: Criterios puntuados por el modelo
Para cada convocatoria, el modelo SHALL puntuar V1, V4, V5, V6, V7 y V8 eligiendo una opción entre cinco (A-E = nota 1-5) de una rúbrica por criterio, con la misma semántica que el motor de reglas (5 = mejor oportunidad). Cada nota SHALL ir acompañada de una confianza entre 0 y 1: la probabilidad de la opción elegida, normalizada sobre las cinco opciones. V2, V3 y V9 SHALL tomar el valor de reglas guardado en la fila vigente.

El modelo SHALL recibir la descripción, las bases reguladoras, el tipo de convocatoria, el presupuesto, los instrumentos y los beneficiarios. Si existe ficha estandarizada `ok`, SHALL recibir además sus secciones relevantes para estos criterios.

#### Scenario: Respuesta válida
- **WHEN** el modelo responde `B` con probabilidad normalizada 0,9 para V7
- **THEN** la fila del CSV tiene `v7_req_tecnicos_tev = 2` y `v7_req_tecnicos_confianza = 0.9`

#### Scenario: Criterios no puntuados por el modelo
- **WHEN** se puntúa una convocatoria
- **THEN** V2, V3 y V9 del cálculo del modelo son iguales a los de reglas de esa misma fila

#### Scenario: Respuesta inválida o fallo de Ollama
- **WHEN** el modelo responde algo distinto de una letra A-E, o Ollama falla, para algún criterio de una convocatoria
- **THEN** esa convocatoria se omite del CSV, el error se muestra por consola y el piloto continúa con las siguientes

### Requirement: Score y nivel comparables
El score y el nivel del modelo SHALL calcularse con la misma fórmula que el motor de reglas, usando el `pesos_snapshot` de la fila vigente y los umbrales de la configuración activa. Así la diferencia entre reglas y modelo se debe solo a los criterios.

#### Scenario: Mismas notas, mismo resultado
- **WHEN** el modelo devuelve para V1, V4, V5, V6, V7 y V8 las mismas notas que las reglas
- **THEN** `score_pct_tev` y `nivel_tev` coinciden con un recálculo de reglas con los mismos pesos y umbrales

### Requirement: CSV del piloto y resumen
El CSV SHALL tener una fila por convocatoria puntuada con: identificadores, título, si tiene ficha, estado de V9, para cada criterio el valor de reglas (y para los seis del modelo, su nota y su confianza), score y nivel de reglas y del modelo, la confianza mínima de la fila y una columna `nivel_analista` vacía. SHALL usar `;` como separador y UTF-8 con BOM, para abrirse bien en Excel en español.

Al terminar, el script SHALL mostrar un resumen con:
- el reparto 1-5 de cada criterio con reglas y con el modelo;
- la confianza media por criterio;
- el reparto de niveles con reglas y con el modelo;
- cuántas filas tienen algún criterio con confianza inferior a 0,6.

#### Scenario: Ninguna convocatoria puntuada
- **WHEN** fallan todas las convocatorias de la muestra
- **THEN** el script termina con error y no escribe CSV

### Requirement: Evaluación contra el analista
`python scripts/piloto_scoring_tev.py --evaluar <csv>` SHALL leer un CSV del piloto con `nivel_analista` relleno en algunas filas, sin conectarse a la base de datos ni a Ollama, y SHALL mostrar sobre las filas etiquetadas:
- el acierto de nivel de reglas;
- el acierto de nivel del modelo;
- el acierto del modelo en las filas con confianza mínima de al menos 0,6;
- los errores agrupados por (nivel del analista → nivel predicho), para reglas y para el modelo.

Las filas con `nivel_analista` vacío SHALL ignorarse.

#### Scenario: Evaluación con etiquetas
- **WHEN** de 10 filas etiquetadas, reglas acierta 4 y el modelo acierta 7
- **THEN** el informe muestra `4/10 (40%)` para reglas y `7/10 (70%)` para el modelo

#### Scenario: Nivel de analista inválido
- **WHEN** alguna fila tiene en `nivel_analista` un valor que no es `azul`, `oportunidad`, `revisar` ni `descartar`
- **THEN** el script termina con error y lista los `codigo_bdns` afectados

#### Scenario: Sin etiquetas
- **WHEN** ninguna fila tiene `nivel_analista` relleno
- **THEN** el script termina con un error que lo indica
