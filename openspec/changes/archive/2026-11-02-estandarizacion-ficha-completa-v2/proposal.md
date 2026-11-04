# Proposal

## Why

La ficha v1 (cambio `estandarizacion-convocatorias-ingesta`) solo guarda el núcleo de matching: dejó fuera a propósito la tramitación, la unidad familiar, los requisitos académicos, de renta y de patrimonio, y el estado a fecha de análisis. La plataforma IDR trabaja con un prompt de extracción más completo (el "prompt de analista BDNS", con esquema propio y vocabularios controlados) y quiere que la ficha que genera este robot siga ese prompt, para no tener dos fichas distintas de la misma convocatoria. La v1 aún no se ha ejecutado con datos reales, así que es el momento de cambiar el esquema antes de llenar la tabla.

## What Changes

- **BREAKING (contenido de `datos`)**: la ficha pasa a `schema_version = "2.0"` con el esquema completo del prompt de la plataforma:
  - metadatos `fecha_analisis` y `moneda`; `id_interno`, `codigo_bdns` y `titulo`;
  - `organo_convocante` (con `tipo_administracion`, `nivel`, órganos gestor y resolutor, cofinanciador y firmante) y `publicacion_oficial`;
  - `ambito_geografico`, `tipo_ayuda`, `instrumento`, `sector`, `finalidad`;
  - `procedimiento_concesion`, `presupuesto` (con `ejercicios` y `subtopes_globales`), `cuantia` (con `tipo_calculo`, `tramos` y `exclusiones`) y `lineas`;
  - `beneficiarios` (con `tipo_persona` y `categorias`), `criterios_elegibilidad` y `unidad_familiar`;
  - `gastos` (con `limites` y `periodo_elegibilidad`), `plazos` (subsanación, alegaciones, resolución, silencio, ejecución, justificación, `estado_a_fecha_analisis` y `dias_restantes_a_fecha_analisis`);
  - tramitación: `presentacion`, `documentacion`, `pago`, `justificacion_requerida`, `obligaciones_post_concesion`, `incumplimientos_reintegro`, `fiscalidad`, `recursos`, `normativa` y `publicidad`;
  - `compatibilidad`, `tags_matching` y `alertas_calidad`.
- **Se conservan las garantías de v1** sobre ese esquema: `cita` literal obligatoria y comprobada en cada regla de elegibilidad, `confianza` por bloque, catálogo cerrado de `campo` (ampliado con los campos del prompt), códigos INE en el ámbito, tipos de beneficiario por tamaño de empresa y régimen de ayudas como enumerado.
- **Prefijos de regla**: los del prompt (`E`, `A`, `R`, `P`, `T`, `S`, `F`) más el `D` (dimensión) de v1. Las reglas admiten `valor_por_miembros` y `fecha_referencia`.
- **Fecha de análisis**: la tarea pasa al LLM la fecha de ejecución (o la indicada con `--fecha-analisis`) y el LLM devuelve el estado y los días restantes a esa fecha. La fecha **no** entra en `hash_texto`: una convocatoria ya estandarizada no vuelve a ser pendiente solo porque pase el tiempo; su estado queda como foto a `fecha_analisis` y se refresca con `--forzar`.
- **Una ficha por convocatoria BDNS**, como en v1: no se usa el array `convocatorias` del prompt. Las líneas internas de la convocatoria van en el bloque `lineas`, y la `descripcion` de BDNS sigue indicando qué convocatoria describir cuando un documento regula varias.
- **Prompt nuevo** `prompts/estandarizacion_v2.md` basado en el prompt de la plataforma, con sus reglas de extracción: alertas de incoherencias internas, ausencias y riesgos; cálculo de fechas derivables (meses de fecha a fecha); textos parafraseados (salvo la `cita`); comprobación de umbrales derivados de IPREM o SMI. `estandarizacion_v1.md` no se edita.
- **Modo simulado y evaluación** adaptados a la ficha v2; el golden set sintético se migra a v2.
- Cambiar el esquema y el prompt vuelve pendiente toda la cartera ya estandarizada con v1 (comportamiento ya previsto en v1).

Fuera de este cambio: ampliar el universo a personas físicas sin actividad económica (el universo sigue siendo PYME, autónomos con actividad y gran empresa), calcular el estado en el momento de la lectura y cualquier cambio en la tabla `convocatoria_estandarizacion`.

## Capabilities

### New Capabilities
Ninguna.

### Modified Capabilities
Las dos capacidades las introduce el cambio `estandarizacion-convocatorias-ingesta`, que debe archivarse (y sincronizar sus specs) antes que este.
- `estandarizacion-convocatorias`: cambian el esquema de la ficha, el prompt versionado, el modo simulado, la comprobación de citas (sobre `criterios_elegibilidad`), los hechos de BDNS y la línea (ahora con el bloque `lineas`) y las opciones de la tarea (`--fecha-analisis`); se añade el requisito de fecha de análisis.
- `evaluacion-estandarizacion`: el conjunto lleva la fecha de análisis en `entrada.json` y las métricas se calculan sobre los campos de la ficha v2.

## Impact

- **Código:** `keywords/ficha_estandarizada.py` (modelos v2, `SCHEMA_VERSION = "2.0"`, citas y estado sobre los nuevos nombres), `keywords/llm_estandarizador.py` (`VERSION_PROMPT = "estandarizacion_v2"`, fecha en el prompt, simulado v2), `keywords/estandarizacion.py` (fecha de análisis en el bucle y en `entrada.json`), `estandarizarConvocatorias.py` (`--fecha-analisis`), `scripts/evaluar_estandarizacion.py` (rutas de campos), `prompts/estandarizacion_v2.md` (nuevo).
- **Pruebas:** `tests/` y `tests/evaluacion/estandarizacion_sintetico/` migrados a v2.
- **Base de datos:** sin migración. La ficha vive en `convocatoria_estandarizacion.datos` (`JSONB`); las filas v1 quedan pendientes por `schema_version` y `version_prompt`.
- **Coste:** la salida crece (de ~4.000 a ~10.000 tokens estimados por convocatoria); el total de la cartera vigente sigue en pocos dólares con `deepseek/deepseek-v4.1-flash`, pero conviene medirlo en la primera prueba.
- **Consumidores:** la plataforma IDR debe leer la ficha v2 (nombres de bloque distintos: `criterios_elegibilidad`, `organo_convocante`, `procedimiento_concesion`, `ambito_geografico`…).
- **Documentación:** `README.md` y `ARQUITECTURA.md`.
- **Ingesta diaria:** sin cambios.
