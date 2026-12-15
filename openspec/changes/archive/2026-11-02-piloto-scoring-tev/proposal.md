# Proposal

## Why

El scoring de reglas (`keywords/scorer.py`) apenas discrimina. Sobre las 7.385 convocatorias con scoring vigente:
- el 92 % cae en `revisar` y ninguna llega a `azul` (el máximo es 78,3 %);
- V7 vale 5 en el 99 % de los casos, V8 vale 3 en el 98 % y V1 vale 3 en el 96 %.

No hay ninguna valoración en `feedback`, así que no se puede entrenar un clasificador supervisado. Un modelo local de decisión (`tev1:4b` en Ollama) puede puntuar los criterios que dependen del texto sin necesitar etiquetas, sin coste por llamada y sin sacar datos de la máquina. Antes de tocar el pipeline hay que medir si lo hace mejor que las reglas, y para eso sirve este piloto.

## What Changes

- Nuevo script de piloto que, sobre una muestra de convocatorias ya puntuadas:
  - pide a `tev1:4b` (Ollama local) una nota 1-5 para **V1, V4, V5, V6, V7 y V8**, con una rúbrica por criterio, y guarda la confianza de cada respuesta;
  - deja **V2, V3 y V9** con su valor de reglas, porque salen de campos BDNS estructurados;
  - recalcula score y nivel con la misma fórmula del motor, los pesos de la fila y los umbrales activos;
  - escribe un CSV que compara reglas y modelo, con una columna vacía `nivel_analista` para que un analista la rellene.
- Muestra estratificada por nivel actual, reproducible y que prioriza las convocatorias con ficha estandarizada (tienen más información sobre pago, requisitos y procedimiento).
- Modo de evaluación sobre el CSV etiquetado: acierto de nivel de reglas frente al modelo, acierto del modelo con confianza alta y errores más frecuentes.
- El piloto es **solo lectura**: no escribe en `scoring_results` ni en ninguna otra tabla, y no cambia el esquema.

Fuera de este cambio:
- integrar el modelo en la ingesta o en una tarea programada;
- cambiar pesos o umbrales;
- corregir el bug de `scorer.py:109`, donde la búsqueda en minúsculas nunca coincide con las claves de `_V1_TIPO_CONVOCATORIA`. Va en un cambio aparte; el piloto compara contra los valores de reglas que ya están guardados.

## Capabilities

### New Capabilities
- `piloto-scoring-tev`: piloto offline que puntúa criterios de scoring con un modelo local de decisión, los compara con el motor de reglas y evalúa ambos contra el nivel que asigna un analista.

### Modified Capabilities
Ninguna.

## Impact

- **Código:**
  - `scripts/piloto_scoring_tev.py` (nuevo).
  - Reutiliza de `keywords/scorer.py` la fórmula de score, la carga de la config activa y las claves de criterios, sin modificar ese módulo.
- **Pruebas:** `tests/test_piloto_scoring_tev.py` (nuevo). No necesita Ollama ni base de datos.
- **Dependencias:** ninguna nueva (`requests` ya está). En la máquina que lo ejecute hace falta Ollama con el modelo `tev1:4b` y soporte de `logprobs` (verificado con Ollama 0.35.0).
- **Base de datos:** solo lectura de `scoring_results`, `convocatorias`, `catalogo_items`, `convocatoria_estandarizacion` y `scoring_config`.
- **Salida:** `output/piloto_scoring_tev/` (ya ignorado por git).
- **Documentación:** `README.md`, una entrada para el script.
- **Ingesta diaria:** sin cambios. `scorer.py` sigue 100 % offline y sin modelo.
