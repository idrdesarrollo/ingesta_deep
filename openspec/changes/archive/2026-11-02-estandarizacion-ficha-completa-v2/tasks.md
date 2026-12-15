# Tasks

Las pruebas se ejecutan con el Python del `.venv`: `python -m unittest discover -s tests`.

## 1. Requisitos previos

- [x] 1.1 Con el usuario: commitear la implementación v1 (rama `sin-robocorp`) y archivar `estandarizacion-convocatorias-ingesta` para que existan `openspec/specs/estandarizacion-convocatorias` y `openspec/specs/evaluacion-estandarizacion`. Verificar con `openspec list --specs` (las dos capacidades aparecen) y `git log -1` (v1 commiteada).

## 2. Ficha v2 (`keywords/ficha_estandarizada.py`)

- [x] 2.1 Sustituir los modelos v1 por los v2 (D1, D2): metadatos, `organo_convocante`, `publicacion_oficial`, `ambito_geografico` con INE, `procedimiento_concesion`, `presupuesto`, `cuantia`, `lineas`, `beneficiarios` (`tipo_persona` y `tipos`), `criterios_elegibilidad` (prefijos `E/A/R/P/T/S/D/F`, catálogo ampliado, `valor_por_miembros` como lista, `fecha_referencia`, `cita`), `unidad_familiar`, `gastos`, `plazos` completos, tramitación, `compatibilidad` (`regimen` + `regimen_minimis`), `recursos`, `confianza` por los bloques de la spec, y `SCHEMA_VERSION = "2.0"`. Verificar con pruebas unitarias: `campo` fuera del catálogo, regla sin `cita`, porcentaje 140, bloque `recursos` ausente, canal `registro_general_xyz` y prefijo `X1` no validan; la regla de renta con dos pares en `valor_por_miembros` valida; `esquema_estricto()` cumple el modo estricto (todo `required`, `additionalProperties: false`, sin `pattern`/`format`/`minimum`).
- [x] 2.2 Adaptar `finalizar_ficha()` y `calcular_estado()` a `criterios_elegibilidad` y `confianza.criterios_elegibilidad`, y fijar `fecha_analisis` en la ficha con la fecha usada. Verificar con las pruebas de citas existentes migradas (literal, tildes y espacios, 90 % de palabras, cita inventada que rebaja `criterios_elegibilidad` a `baja`, estado `ok` / `revision`) y una prueba que comprueba que `fecha_analisis` de la ficha es la indicada aunque el LLM devuelva otra.

## 3. Prompt y cliente LLM (`prompts/`, `keywords/llm_estandarizador.py`)

- [x] 3.1 Escribir `prompts/estandarizacion_v2.md` según D4 a partir del prompt de la plataforma (rol, reglas de extracción del requisito "Reglas de extracción", vocabularios, una sola convocatoria por `descripcion`, `lineas`, catálogo de `campo`, prefijos, `cita`, `confianza`, cálculo del estado, tabla INE) sin editar `estandarizacion_v1.md`. Verificar con `git diff --stat prompts/estandarizacion_v1.md` (sin cambios) y una prueba que comprueba que el prompt contiene el catálogo completo de `campo` y los valores de `instrumento`.
- [x] 3.2 Cambiar `VERSION_PROMPT` a `estandarizacion_v2` y añadir `fecha_analisis` a `construir_mensajes()` y `estandarizar()` (bloque `<fecha_analisis>` fuera de `<documento>`), con `json_schema` de nombre `ficha_estandarizada_v2`. Verificar con las pruebas del cliente migradas (válida, inválida y válida, dos inválidas, HTTP 429 y clave enmascarada) y una prueba de prompt que comprueba el bloque de fecha.
- [x] 3.3 Reescribir el modo simulado para la ficha v2 (D5), con el estado calculado desde la fecha de análisis. Verificar con pruebas: misma entrada y fecha dan la misma ficha, "máximo 50 empleados" da la regla `D` de `plantilla`, fin de solicitud 2026-11-15 con fecha 2026-12-01 da `cerrada`, fecha entre inicio y fin da `abierta` con los días correctos, y la frase de inyección no cambia la ficha.

## 4. Orquestación y tarea

- [x] 4.1 Añadir `fecha_analisis` a `Opciones` y `validar_opciones()` (formato `AAAA-MM-DD`, hoy por defecto), pasarla en el bucle de `keywords/estandarizacion.py` al LLM y a `finalizar_ficha()`, guardarla en `entrada.json`, y añadir `--fecha-analisis` a `estandarizarConvocatorias.py`. Verificar con pruebas: fecha inválida falla sin conectar, fecha por defecto es hoy, la ficha guardada lleva la fecha indicada, una segunda ejecución con otra fecha y el mismo texto no llama al LLM, una fila con `schema_version = '1.0'` vuelve a ser pendiente, y las pruebas del bucle existentes siguen pasando.

## 5. Evaluación

- [x] 5.1 Migrar el mini-conjunto `tests/evaluacion/estandarizacion_sintetico/` a v2 (mismos tres casos y textos, `fecha_analisis` fija en `entrada.json`, `esperado.json` v2 revisado) y añadir un caso de líneas internas al de internacionalización. Verificar con la prueba existente de que todos los `esperado.json` validan contra v2.
- [x] 5.2 Actualizar `scripts/evaluar_estandarizacion.py` a las rutas de v2 (lista de la spec), usar la `fecha_analisis` de cada `entrada.json` y registrar como `invalidos` los `esperado.json` que no validan. Verificar con la prueba del script en modo simulado (todas las métricas presentes, caso incompleto y caso v1 listado como inválido) y comprobando que dos ejecuciones dan el mismo `estado_a_fecha_analisis`.

## 6. Documentación y cierre

- [x] 6.1 Actualizar `README.md` y `ARQUITECTURA.md`: ficha v2 (bloques, adaptaciones de D2), `--fecha-analisis`, que el estado es una foto a `fecha_analisis` refrescable con `--forzar`, y que la plataforma IDR debe leer los nombres v2. Verificar revisando que ambos documentos mencionan `schema_version 2.0`, `estandarizacion_v2` y `--fecha-analisis`.
- [x] 6.2 Ejecutar todas las pruebas (`python -m unittest discover -s tests`) y `openspec validate estandarizacion-ficha-completa-v2`, y verificar que pasan.
- [ ] 6.3 Con el usuario: `python estandarizarConvocatorias.py --codigo <codigo> --prueba` en 3-5 convocatorias reales; revisar las fichas, la tasa de `error` y el coste del resumen frente a v1. Verificar que se generan `entrada.json` y `ficha.json` v2 y anotar el coste por convocatoria.
