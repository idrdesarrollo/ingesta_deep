# Tasks

## 1. Funciones puras del piloto

- [x] 1.1 Crear `scripts/piloto_scoring_tev.py` con las rúbricas A-E de V1, V4, V5, V6, V7 y V8, `construir_estado` (campos de la convocatoria + secciones de la ficha, truncado a 12.000 caracteres) y `construir_prompt` (State → Task → Options). Verificar con tests en `tests/test_piloto_scoring_tev.py`: el estado va primero, salen las cinco opciones A-E, el truncado se aplica y la ficha solo aporta las secciones previstas
- [x] 1.2 Implementar `probabilidades` (normalización sobre A-E desde `top_logprobs`) e `interpretar` (letra → nota 1-5 y confianza; `ValueError` si no es A-E). Verificar con tests: tokens con espacio inicial, letras ausentes del top 5, tokens que no son letra y respuesta inválida
- [x] 1.3 Implementar `resumen` (reparto 1-5 por criterio, confianza media, niveles, filas con confianza < 0,6) y `evaluar` (aciertos de reglas y del modelo, acierto con confianza alta, errores agrupados; filas sin etiqueta ignoradas; error con nivel inválido o sin etiquetas). Verificar con tests que reproducen los escenarios de la spec (4/10 frente a 7/10, nivel inválido, sin etiquetas)

## 2. Muestra, llamada a Ollama y CLI

- [x] 2.1 Implementar la consulta de muestra estratificada (`row_number` por nivel, prioridad de ficha `ok`, orden `md5(id || semilla)`) y la carga de instrumentos y beneficiarios desde `catalogo_items`. Verificar contra la base de datos local que `--n 9` devuelve 3 convocatorias por nivel y que dos ejecuciones con la misma semilla dan la misma lista
- [x] 2.2 Implementar la llamada a `POST /api/generate` (`think false`, `temperature 0`, `num_predict 1`, `num_ctx 8192`, `logprobs`) y `puntuar`: seis criterios del modelo, V2, V3 y V9 de reglas, y score y nivel con `scorer._calcular_score`, el `pesos_snapshot` de la fila y los umbrales de `scorer.cargar_config_activa`. Verificar con un test (HTTP simulado) que, con las mismas notas que las reglas, el score y el nivel coinciden con el recálculo de reglas
- [x] 2.3 Implementar `main`: argumentos `--n` (≥ 1), `--semilla`, `--modelo` (por defecto `tev1:4b`), `--ollama-url` y `--evaluar`; errores por convocatoria sin abortar; CSV `;` UTF-8 con BOM en `output/piloto_scoring_tev/`; error sin CSV si no se puntúa ninguna. Verificar con un test que un fallo de Ollama en una convocatoria la omite y la siguiente se puntúa, y que `--n 0` falla sin conectarse
- [x] 2.4 Añadir una entrada en `README.md` con los dos comandos (piloto y `--evaluar`), los requisitos (Ollama con `tev1:4b`) y que el piloto es solo lectura. Verificar que los comandos documentados coinciden con el `--help` del script

## 3. Verificación de integración

- [x] 3.1 Ejecutar `python -m unittest discover tests` y verificar que pasan todos los tests (los nuevos y los existentes)
- [x] 3.2 Ejecutar `python scripts/piloto_scoring_tev.py --n 6` contra Ollama y la base de datos locales. Verificar que se genera el CSV, que el resumen sale por consola y que el número de filas de `scoring_results` no cambia (contar antes y después)
