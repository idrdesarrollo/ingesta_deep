# evaluacion-estandarizacion Specification

## Purpose
Golden set y script de evaluación que miden, campo a campo y sin base de datos, la calidad de las fichas estandarizadas generadas por el LLM frente a fichas revisadas por una persona.

## Requirements

### Requirement: Conjunto de evaluación
El conjunto SHALL ser un directorio con una carpeta por caso (`<codigo_bdns>/`) que contiene:
- `entrada.json`: hechos de BDNS, fecha de análisis y texto enviado, con el formato que deja `estandarizarConvocatorias.py --prueba`;
- `esperado.json`: la ficha revisada por una persona, válida contra el esquema vigente (`schema_version = "2.0"`) y calculada a la fecha de análisis de su `entrada.json`.

El conjunto real SHALL vivir fuera del repositorio. En el repositorio SHALL vivir un mini-conjunto sintético (`tests/evaluacion/estandarizacion_sintetico/`) de al menos 3 casos con textos inventados: uno solo PYME, uno con exclusión de gran empresa y uno con minimis. Un caso cuyo `esperado.json` no valide contra el esquema vigente SHALL listarse como inválido en el informe y no SHALL evaluarse.

#### Scenario: Caso sin ficha esperada
- **WHEN** una carpeta tiene `entrada.json` pero no `esperado.json`
- **THEN** el caso se omite y el informe lo lista como incompleto

#### Scenario: Mini-conjunto válido
- **WHEN** se validan los `esperado.json` del mini-conjunto sintético contra el esquema de la ficha v2
- **THEN** todos validan

#### Scenario: Ficha esperada de una versión anterior
- **WHEN** un `esperado.json` del conjunto real sigue el esquema v1
- **THEN** el informe lo lista como inválido y la evaluación continúa con el resto

### Requirement: Script de evaluación
`python scripts/evaluar_estandarizacion.py --conjunto <dir> [--proveedor openrouter|simulado] [--modelo <id>]`, ejecutado con el Python del `.venv`, SHALL estandarizar cada `entrada.json` con la fecha de análisis que contiene, sin conectarse a ninguna base de datos, y SHALL escribir en `output/evaluacion_estandarizacion/` un informe en JSON y Markdown con:
- **acierto exacto** de los escalares: `organo_convocante.nivel`, `organo_convocante.tipo_administracion`, `instrumento`, `procedimiento_concesion.tipo`, `compatibilidad.regimen`, `beneficiarios.tipo_persona`, `cuantia.tipo_calculo`, `presupuesto.total`, importes mínimo y máximo por beneficiario, porcentaje máximo, fechas de inicio y fin de solicitud y `plazos.estado_a_fecha_analisis`;
- **precisión y recall** de las listas: tipos de beneficiario, CCAA, provincias, CNAE incluidos y excluidos, `sector`, códigos de `lineas` y reglas de elegibilidad comparadas por (`campo`, `operador`, `valor`, `obligatorio`);
- **porcentaje de citas verificadas**;
- tokens, coste total y por caso, latencia media y p95;
- los casos con diferencias, campo por campo.

#### Scenario: Informe con diferencias
- **WHEN** en un caso esperado `beneficiarios.tipos = ["microempresa","pequena","mediana"]` y el LLM devuelve `["microempresa","pequena","mediana","gran_empresa"]`
- **THEN** el informe baja la precisión de tipos de beneficiario y lista el caso con el valor sobrante

#### Scenario: Evaluación sin base de datos
- **WHEN** se ejecuta el script sin variables `DB_*` definidas
- **THEN** la evaluación se completa igualmente

#### Scenario: Estado reproducible
- **WHEN** se evalúa dos veces el mismo caso en días distintos
- **THEN** el estado a fecha de análisis se calcula con la fecha del `entrada.json` y el resultado de `plazos.estado_a_fecha_analisis` es el mismo

### Requirement: Prueba de regresión del mecanismo
Una prueba automática SHALL ejecutar la evaluación con el modo simulado sobre el mini-conjunto sintético y comprobar que el informe se genera con todas sus métricas. Este cambio MUST NOT fijar umbrales mínimos de calidad sobre el conjunto real; se fijarán cuando exista una línea base.

#### Scenario: Ejecución sin red
- **WHEN** se corren las pruebas sin base de datos ni `OPENROUTER_API_KEY`
- **THEN** la prueba de evaluación de la estandarización pasa con el modo simulado
