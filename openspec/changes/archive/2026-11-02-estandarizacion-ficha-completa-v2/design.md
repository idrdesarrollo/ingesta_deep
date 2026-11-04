# Design

## Context

Motivación: ver `proposal.md`. Requisitos: los deltas de `specs/estandarizacion-convocatorias` y `specs/evaluacion-estandarizacion`.

Estado actual (implementado con el cambio `estandarizacion-convocatorias-ingesta`, aún sin archivar):
- `keywords/ficha_estandarizada.py`: modelos Pydantic v1 con `extra='forbid'` y todos los campos obligatorios; `esquema_estricto()` quita del JSON Schema las palabras clave que no todos los proveedores aceptan en modo estricto (`pattern`, `format`, `minimum`…) y Pydantic valida al recibir. `finalizar_ficha()` añade `cita_verificada`, alertas y calcula el `estado` sobre `elegibilidad` y `confianza`.
- `keywords/llm_estandarizador.py`: `VERSION_PROMPT`, `construir_mensajes(hechos, texto, seleccionado)`, OpenRouter con un reintento y modo simulado.
- `keywords/estandarizacion.py`: bucle por convocatoria; `hash_texto(hechos, texto)` decide si está pendiente junto con `schema_version` y `version_prompt`.
- `scripts/evaluar_estandarizacion.py`: escalares y listas definidos por ruta (`organo.nivel`, `elegibilidad`…).
- La tabla guarda la ficha en `datos JSONB`: el cambio de esquema no toca la base.

El prompt de la plataforma está pensado para N convocatorias por documento, con `FECHA_ANALISIS` como plantilla y `campo` libre. Las decisiones del usuario (01/10/2026) fijan cómo encaja aquí: esquema completo, estado devuelto por el LLM, una ficha por convocatoria BDNS y catálogo cerrado ampliado.

## Goals / Non-Goals

**Goals:**
- La ficha v2 contiene todo lo que pide el prompt de la plataforma para una convocatoria, con los mismos nombres de bloque y vocabularios, salvo las adaptaciones de D2.
- Se mantienen las garantías de v1: salida estricta y validada, un reintento, citas comprobadas, confianza por bloque, estado `ok` / `revision` / `error` y reejecución sin coste duplicado.
- La fecha de análisis no hace caducar la ficha a efectos de "pendiente".

**Non-Goals:**
- Convivencia de v1 y v2: el código solo genera y valida v2. Las filas v1 se reescriben al volver a ser pendientes.
- Cambiar el universo, la tabla o el preprocesado.
- Recalcular el estado al leer la ficha (descartado por el usuario).

## Decisions

### D1. Sustituir los modelos v1 por los v2 en el mismo módulo
`keywords/ficha_estandarizada.py` pasa a definir solo la ficha v2 (`SCHEMA_VERSION = "2.0"`), con un modelo por bloque y los enumerados del prompt como `Literal`. Se mantienen `esquema_estricto()`, `validar_ficha()`, `cita_verificada()`, `finalizar_ficha()` y `calcular_estado()` con la misma firma; cambian las rutas (`criterios_elegibilidad`, `confianza.criterios_elegibilidad`).

*Alternativa descartada:* mantener v1 y v2 en paralelo con un selector. No hay consumidores de fichas v1 (no se ha ejecutado con datos reales) y duplicaría modelos, pruebas y evaluación.

### D2. Adaptaciones del esquema del prompt
Lo que el prompt deja libre o no cabe en `json_schema` estricto se ajusta así (el detalle normativo está en la spec):

| Prompt | v2 | Motivo |
|---|---|---|
| Array `convocatorias` | Un solo objeto en la raíz con los metadatos | Una ficha por convocatoria BDNS (decisión del usuario); las líneas van en `lineas`. |
| `campo` snake_case libre | Catálogo cerrado (v1 + `tipo_entidad`, `sede_social_ccaa`, `empadronamiento_municipio`, `edad`, `situacion_laboral`, `nivel_estudios`, `nota_media`, `renta_familiar`, `patrimonio`) + `otro` | El matching evalúa reglas automáticamente. Se mantiene `al_corriente_obligaciones` de v1 en lugar del `al_corriente_hacienda_ss` del ejemplo del prompt, que cubre lo mismo. |
| `valor_por_miembros` objeto libre | Lista de `{miembros: int, valor: número}` | El modo estricto exige `additionalProperties: false`; un diccionario de claves arbitrarias no cabe. |
| `ambito_geografico.ccaa/provincia/municipio` texto | Listas de `{codigo_ine, nombre}` para CCAA y provincias; municipios como lista de texto | Códigos INE para el matching (v1); una convocatoria puede abarcar varias. |
| Canal `registro_general_<organismo>` | Enumerado `registro_general`; el organismo va en `presentacion.lugares` | Un enumerado no admite sufijos variables. |
| `compatibilidad.regimen_minimis` texto | Se mantiene, y se añade `regimen` (enumerado de v1) | El matching necesita el régimen como valor cerrado. |
| `beneficiarios.tipo_persona` | Se mantiene, y se añade `tipos` (tamaños de v1) | El matching de empresas depende del tamaño. |
| `sector` snake_case | Se mantiene, y se añade `sectores_cnae` (incluidos y excluidos) | CNAE para el matching (v1). Admite la letra de sección (`A`–`V`, CNAE-2025: la que usa BDNS) además de división, grupo o clase: BDNS y muchos textos solo dan la sección, y la primera prueba real falló al exigir solo códigos numéricos. |
| Prefijos `E/A/R/P/T/S/F` | Se añade `D` | Requisitos de dimensión de empresa (v1). |
| — | `cita` en cada regla y bloque `confianza` | Garantías de v1. |

Todos los campos siguen siendo obligatorios, los opcionales `X | None` sin defecto, y `extra='forbid'`. Los nombres de los bloques de `confianza` se listan en la spec; `tramitacion` agrupa presentación, documentación, pago, justificación, recursos y publicidad para no pedir doce confianzas sueltas.

### D3. Fecha de análisis
- `Opciones` gana `fecha_analisis: date`; `validar_opciones` acepta `"AAAA-MM-DD"` o ausente (hoy), y la CLI añade `--fecha-analisis`.
- `construir_mensajes(hechos, texto, seleccionado, fecha_analisis)` añade un bloque `<fecha_analisis>` fuera de `<documento>`; el prompt explica cómo calcular `estado_a_fecha_analisis` y `dias_restantes_a_fecha_analisis`.
- `finalizar_ficha` sobrescribe `datos.fecha_analisis` con la fecha usada (el LLM no la decide).
- `hash_texto(hechos, texto)` no cambia: la fecha queda fuera, así que el estado guardado es una foto a `fecha_analisis` y solo se actualiza con `--forzar`.
- `entrada.json` de la prueba incluye `fecha_analisis`, y la evaluación la reutiliza: los casos son reproducibles.

*Alternativa descartada:* calcular el estado en código al leer (propuesta inicial), descartada por el usuario para seguir el prompt de la plataforma.

### D4. Prompt `estandarizacion_v2.md`
Se crea a partir del prompt de la plataforma conservando su rol, reglas de extracción y vocabularios, con estos cambios: sin plantillas `{{FECHA_ANALISIS}}` ni `{{DOCUMENTOS}}` (la fecha, los hechos y el documento van en el mensaje de usuario, como en v1); sin las reglas de salida sobre markdown y `JSON.parse` (las impone `response_format`); una sola convocatoria, la de la `descripcion` BDNS; la orden de ignorar instrucciones dentro de `<documento>`; las reglas de `cita`, `confianza`, catálogo cerrado e INE de v1; y la tabla INE. `estandarizacion_v1.md` se conserva sin editar.

### D5. Modo simulado v2
Construye la ficha v2 con los hechos BDNS (D8 de v1, con los nombres nuevos) y calcula el estado de forma determinista: `proxima` si la fecha de análisis es anterior al inicio, `cerrada` si es posterior al fin, `abierta` si está entre ambos (días restantes = fin − fecha), `indeterminada` si falta alguna fecha. El resto de bloques van vacíos o nulos y `id_interno` se deriva del código BDNS (`BDNS-<codigo>`).

### D5b. Cuándo una ficha va a revisión
En las tres primeras fichas reales (01/10/2026) todas quedaron en `revision` con todas las citas verificadas: el LLM marcaba `baja` en bloques cuyo dato el documento no trae (`sectores_cnae` casi siempre, `compatibilidad`, `presupuesto`, `tramitacion`). Se corrige en dos sitios:
- **Prompt:** `baja` significa texto ambiguo, contradictorio o dudoso; un dato ausente va a nulo, con confianza `alta` y, si es relevante, alerta.
- **Estado:** `calcular_estado()` solo mira las citas no verificadas y la confianza de `BLOQUES_CLAVE = (beneficiarios, criterios_elegibilidad, ambito_geografico, plazos)`, los que decide el matching. La confianza del resto se guarda igual en la ficha para quien la quiera usar.

*Alternativa descartada:* solo el cambio de prompt. Depende de que el modelo lo siga; el filtro en código hace el estado estable aunque el modelo siga marcando `baja` por ausencia.

### D6. Evaluación
Las rutas de escalares y listas de `scripts/evaluar_estandarizacion.py` pasan a las de v2 (lista cerrada en la spec). Un `esperado.json` que no valida contra v2 se registra como `invalidos` en el informe en lugar de abortar la evaluación. El mini-conjunto sintético se reescribe en v2 conservando los tres casos y sus textos, con `fecha_analisis` fija en `entrada.json`.

## Risks / Trade-offs

- **[Esquema grande en modo estricto: algún proveedor de OpenRouter lo rechaza o falla más]** → validación Pydantic y reintento; vigilar la tasa de `error` en la primera prueba. Si es alta, cambiar `LLM_MODELO` o partir la ficha en dos llamadas (núcleo y tramitación) en una v3.
- **[Más salida, más coste y latencia]** → el resumen ya muestra tokens y coste; medirlo con `--prueba` en 3-5 convocatorias antes de lanzar "Pendientes".
- **[Ventana de contexto]** → la salida pasa de ~4.000 a ~10.000 tokens; con 240.000 caracteres de entrada (~60.000 tokens) sigue cabiendo en el modelo por defecto. Si se cambia de modelo, bajar `ESTANDARIZACION_MAX_CARACTERES`.
- **[Estado desfasado]** → el estado es una foto a `fecha_analisis`; quien lea la ficha debe usar esa fecha. Se documenta en el README y se refresca con `--forzar`.
- **[Bloques de personas físicas casi siempre vacíos con el universo actual]** → aceptado: el esquema es el de la plataforma; `unidad_familiar.aplica = false` y reglas `A`/`R`/`P` ausentes son lo esperable.
- **[La plataforma IDR lee nombres de bloque distintos de v1]** → no hay fichas v1 en uso; avisar al equipo de la plataforma antes de la primera ejecución real.

## Migration Plan

0. Commitear la implementación v1 (hoy está sin confirmar en la rama `sin-robocorp`), para que la vuelta atrás sea posible.
1. Archivar antes `estandarizacion-convocatorias-ingesta` (sincroniza sus specs, sobre las que este cambio aplica `MODIFIED`).
2. Implementar y pasar las pruebas (`python -m unittest discover -s tests`).
3. Sin migración de base. Probar con `--codigo <codigo> --prueba` en 3-5 convocatorias reales y medir coste.
4. Ejecutar `--pendientes` por lotes: las filas v1, si las hubiera, se reescriben.

**Vuelta atrás:** restaurar los módulos v1 desde git; las filas escritas en v2 volverían a ser pendientes por `schema_version`.
