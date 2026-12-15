# Design

## Context

- **Catálogo de procedimientos** (base de la plataforma `plataforma_IDR`):
  - `procedimiento`: `id` uuid, `nombre`, `descripcion` (hasta 1000 caracteres), `grupo` (`subvenciones` | `fiscalidad`), `predeterminado`, `archivado_en`.
  - `fase_procedimiento`: `procedimiento_id`, `orden`, `nombre`, `duracion_dias`, `responsable`.
  - Hoy hay 12 procedimientos con ids fijos `a9000000-…` (it09_001, it30_003, it34_008): 6 de `subvenciones` y 6 de `fiscalidad`. Se editan desde la Consola. Hoy las descripciones son de una línea ("Proyecto CDTI, un hito."); IDR las va a ampliar.
- **Asignación actual**: `convocatoria_plataforma.procedimiento_id`, a mano. Su `id` es `convocatorias.uuid` de la base de ingesta, que es **esta** base (la plataforma le añadió `uuid` y `checklist_adecuacion`). La plataforma ya lee esta base con `DATABASE_URL_INGEST`, así que podrá leer la sugerencia con un JOIN por `convocatorias.id`.
- **Volumen** (2026-12-09): 8.759 convocatorias. No cerradas: 1.471 (896 Abierta, 263 SinDatos, 176 Indefinida, 136 Pendiente).
- **Modelo**: `typesafe/jev-1.13` no es un modelo de chat. Es un "structured decision model" que se llama por `POST https://openrouter.ai/api/alpha/decisions` con:
  - `model`;
  - `state`: texto, objeto o array;
  - `questions`: mapa clave → `{type, instructions, criteria}`.

  Una pregunta `choice` devuelve en `answers[clave]` la opción elegida, `probabilities` (una por clave de `criteria`, suman 1) y `confidence`. Puede devolver `refusal`. Precio: 0,042 $ por millón de tokens de entrada y 0 $ por los de salida. Sin `temperature`. La documentación avisa de que una respuesta sin la clave, con `refusal` o con un tipo inesperado se trata como "no contestada". Sus ejemplos de respuesta son de la 1.14: el formato de la 1.13 está sin confirmar.
- **Patrones del robot que se siguen**:
  - `resumirConvocatorias.py`: lotes por id, hilos a OpenRouter, `[AVISO]`/código 0 si el servicio no responde, código 1 si rechaza la clave, tope de 3 errores pendientes, `--ensayo` en sesión de solo lectura;
  - `keywords/llm_estandarizador.py`: cliente OpenRouter, `ErrorHTTP`, clave nunca en mensajes;
  - `keywords/registro_errores.Ejecucion`: único escritor de errores.

## Goals / Non-Goals

**Goals:**
- Que el detalle de los procedimientos lo pongan los datos de la plataforma, no el código: sin listas de procedimientos, órganos ni palabras clave en el robot.
- Que cambiar ese detalle se refleje solo, sin tocar el código ni lanzar nada a mano.
- Coste y tiempo despreciables frente al resto del proceso diario.

**Non-Goals:**
- Corregir o dar por buena la sugerencia (es de la plataforma).
- Ajustar umbrales de confianza o decidir cuándo aplicar la sugerencia automáticamente.
- Usar la sugerencia en el scoring, el embedding o la estandarización.

## Decisions

### 1. Una pregunta `choice` de Jev, con los procedimientos como opciones
- **Clave de cada opción** (`criteria`): el `id` uuid del procedimiento (36 caracteres). Es estable aunque cambie el nombre, y es lo que usa la plataforma.
- **Texto de cada opción**: el nombre, la descripción, la marca "procedimiento general por defecto" si es el `predeterminado`, y sus fases en orden (nombre, duración y responsable).
- **Instrucciones**: genéricas. Preguntan qué procedimiento de tramitación correspondería a un expediente de esta convocatoria, según el tipo de ayuda, el organismo y cómo se tramita, y dicen que el general por defecto es para las ayudas que no encajan en uno específico. No nombran ningún procedimiento.
- **Lo que se guarda**: `probabilities` tal cual. Encaja con el "porcentaje por procedimiento" que se pide, y Jev las da calibradas.
- **Respuesta real de la 1.13** (sonda del 2026-12-09, tarea 1.1, 3 convocatorias: CDTI, Madrid y catalán):
  ```
  {"model": "typesafe/jev-1.13-20260917",
   "answers": {"procedimiento": {"type": "choice",
       "choice": "a9000000-…-000000000001",
       "probabilities": {"a9000000-…-000000000001": 0.76, "…003": 0.1, "…004": 0.14, "…002": 0, …},
       "confidence": 0.71}},
   "usage": {"input_tokens": 1066, "output_tokens": 307, "cost": 4.4772e-05, …},
   "id": "gen-dec-…", "provider": "TypeSafe"}
  ```
  - Acepta uuid como clave de `criteria` y un objeto como `state`.
  - Las probabilidades vienen con 2 decimales, a veces como enteros `0`/`1`, y traen todas las opciones.
  - `confidence` es una medida propia de Jev y **no** coincide con la probabilidad del ganador (0,71 frente a 0,76). La `confianza` que se guarda es `probabilities[choice]`, como dice la spec; `confidence` no se usa.
  - `output_tokens` aparece, pero no se cobra.
  - Coste real: ~0,00004 $ por convocatoria con ~1.000 tokens (solo metadatos y resumen).
- **Alternativa descartada**: una pregunta `noul` por procedimiento, que daría un encaje absoluto de cada uno. Son N peticiones de decisión en vez de una, las probabilidades no son comparables entre sí y no se elige un ganador. El predeterminado ya hace de "ninguno específico".

### 2. `state` como objeto JSON con lo que ya tiene la convocatoria
- **Contenido**:
  - `bdns`: los mismos metadatos que el resumen (título oficial, órgano, presupuesto, plazo, finalidad, beneficiarios, sectores, regiones, instrumentos);
  - `resumen`: título, resumen y objetivo, si existen;
  - `bases`: los fragmentos de `objeto`, `beneficiarios` y `cuantia`.
- **Reglas que se reutilizan del resumen**:
  - los metadatos de BDNS ya formateados (órgano con sus artículos en su sitio, importes y fechas en formato español, plazo con origen `calculada` como texto y listas de catálogo) con `resumen.datos_bdns(meta)`. Se extrae de `resumen.entrada()`, que la usa con el mismo texto de salida, así que no cambia el prompt del resumen ni su `VERSION_PROMPT`;
  - los fragmentos se recortan con `resumen.seleccion()`.
- **La consulta es propia** de `sugerirProcedimiento.py`: filtra por vigencia en vez de por `created_at`, añade título, resumen y objetivo, y no lleva huella SQL.
- **Alternativa descartada**: reutilizar `resumen.entrada()`. Su texto lleva instrucciones del resumen ("usa solo los datos de BDNS; el objetivo…") que confundirían a Jev.

### 3. Huella de la entrada calculada en Python
- **Qué es**: `huella = sha256(json canónico de {version, modelo, state, criteria, instrucciones})`. Cubre todo lo que ve el modelo.
- **Cómo se usa**: en cada ejecución se arma la entrada de las ~1.470 no cerradas por lotes de 50 (una consulta de metadatos y otra de fragmentos por lote, como en el resumen) y se compara con la guardada. Solo las distintas, o las que no tienen fila, van a Jev.
- **Qué se consigue**: con una sola regla se cubren todos los casos: datos de BDNS, resumen rehecho, fragmentos que llegan, detalle del catálogo, procedimientos que se archivan o se crean, cambio de modelo o de versión. No hace falta "esperar a los documentos" como en el resumen: si llegan después, la huella cambia y se reclasifica por céntimos.
- **Alternativa descartada**: una huella SQL como `resumen.SQL_HUELLA`. No ve los fragmentos ni el catálogo, que está en otra base.

### 4. Orden y límite
- **Dos pasadas**: primero las convocatorias sin sugerencia y después las de huella cambiada, ambas por id ascendente. `--limite` cuenta las dos.
- **Hilos**: 8 peticiones a la vez, como el resumen.
- **Reintentos**: 2 por convocatoria ante fallos transitorios, con 5 s de espera.
- **En el `.bat`**: `LIMITE_PROCEDIMIENTOS=2000` cubre en un día una reclasificación completa tras un cambio del catálogo (~1.470 × ~4.000 tokens ≈ 0,25 $).

### 5. Catálogo leído de la plataforma (opción a, decisión del usuario)
- **Conexión**: `keywords/db.py` gana `conectar_plataforma()`. Abre una sesión de solo lectura (`set_session(readonly=True)`) con `PLATAFORMA_DB_NAME`, `_USER`, `_PASSWORD`, `_HOST`, `_PORT` y, opcional, `_SSLMODE`, reutilizando `_connect()` con un prefijo. Se recomienda en la plataforma un rol con `SELECT` solo sobre `procedimiento` y `fase_procedimiento` (el SQL lo lanza el usuario).
- **Lectura**: una consulta al empezar; la conexión se cierra enseguida.
- **Fallos**: sin conexión → `[AVISO]` y código 0, porque una sugerencia no debe parar el proceso diario. Faltan las variables → código 2: es configuración.
- **Alternativa descartada (b)**: copiar los ids y textos al robot. Habría que mantenerla a mano en dos sitios, y el detalle que IDR va a ir añadiendo no llegaría solo.

### 6. Cliente de la Decisions API en `keywords/llm_estandarizador.py`
- **Función**: `decision(config, state, preguntas, timeout)` → `(answers, usage)`. Lanza `ErrorHTTP` (≥ 400, sin la clave) y deja pasar las excepciones de red de `requests`, igual que `peticion()`. Reutiliza `OPENROUTER_API_KEY` y `cargar_config()`.
- **URL**: una constante, `https://openrouter.ai/api/alpha/decisions`. No cuelga de `LLM_BASE_URL` (`/api/v1`): es otra ruta y otra versión de la API.
- **Modelo y versión**: constantes de `keywords/procedimientos.py` (`MODELO = "typesafe/jev-1.13"`, `VERSION = "1"`). No hay variable de entorno, porque `LLM_MODELO` es el modelo de chat y este no es intercambiable con él. Cambiar el modelo es un cambio de código, y la huella hace que se reclasifique todo.
- **Modo simulado**: `LLM_PROVEEDOR=simulado` → código 2, como el resumen. Una sugerencia falsa con huella válida no se rehace nunca.

### 7. Tabla `convocatoria_procedimiento` (migración 018)
```
convocatoria_id   BIGINT PRIMARY KEY REFERENCES convocatorias(id) ON DELETE CASCADE
procedimiento_id  UUID NOT NULL            -- el más probable; id de la plataforma, sin FK (otra base)
confianza         NUMERIC(5,4) NOT NULL CHECK (confianza BETWEEN 0 AND 1)
probabilidades    JSONB NOT NULL           -- {"<uuid>": 0.8123, ...}, todas las opciones ofrecidas
huella            TEXT NOT NULL
version           TEXT NOT NULL            -- '<VERSION>-<modelo>'
tokens_entrada    INTEGER
coste             NUMERIC(12,6)
created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
INDEX (procedimiento_id)
```
- **Escritura**: UPSERT por `convocatoria_id`, poniendo `updated_at = now()`. Una transacción por lote, con la conexión transaccional como en el resumen.
- **Etapa de error**: la migración añade `procedimiento` al CHECK de `errores_procesamiento.etapa`.
- **Por qué una tabla aparte y no columnas en `convocatorias`**: el UPSERT de `datBBDD.py` no la toca, y la plataforma la lee sin mezclarla con los datos de BDNS.
- **Alternativa descartada**: una fila por convocatoria y procedimiento. Sería útil para filtrar en SQL "probabilidad de X > 0,5", pero se puede hacer igual con `probabilidades ->> '<uuid>'`, y JSONB guarda de una vez el conjunto evaluado.

### 8. Validación y errores
- **Respuesta válida**: `answers.procedimiento.type == 'choice'`, `choice` es uno de los ids ofrecidos, las claves de `probabilities` son exactamente las ofrecidas, cada valor es numérico y está en [0, 1] y la suma es 1 ± 0,01. Si no, el fallo se registra con etapa `procedimiento`.
- **Clasificación de los fallos**:
  - red, 429 o 5xx tras los reintentos → `ServicioNoDisponible` (aviso, código 0, nada registrado);
  - 401, 402 o 403 → `AccesoDenegado` (código 1);
  - 400 y 404 → error de la convocatoria (registrado).
- **Cierre de errores**: `Ejecucion.resolver_procedimientos()` pone `resuelto` a los errores pendientes cuya convocatoria tiene sugerencia con `updated_at` posterior al error.

## Risks / Trade-offs

- **La respuesta de la 1.13 tiene otra forma** (la API es `alpha` y los ejemplos son de la 1.14) → la primera tarea es una petición real con 2–3 convocatorias para fijar la forma antes de escribir la validación. Si cambia más adelante, la validación lo convierte en errores `procedimiento` visibles: nada se guarda mal.
- **Las descripciones actuales son pobres** → la sugerencia será floja hasta que IDR las amplíe: seguramente casi todo irá a "Subvención estándar". Además hay pares que la convocatoria no distingue (CDTI H1/H2, ENISA/ENISA 10 fases) y saldrán repartidos. Es el comportamiento esperado: se mejora con el detalle del catálogo, sin tocar el código. El ensayo lo hace visible antes de activar el paso.
- **Las probabilidades son relativas** (suman 1): un 90 % significa "más que los demás", no "encaja seguro" → se documenta así. El procedimiento predeterminado hace de opción general.
- **Credenciales de la base de la plataforma en la máquina del robot** → rol de solo lectura limitado a dos tablas y sesión `readonly`.
- **Rearmar la entrada de ~1.470 convocatorias en cada ejecución** → son ~30 lotes con 2 consultas cada uno, segundos frente al resto del proceso. Si las no cerradas crecen mucho, se puede filtrar antes por `updated_at` de la convocatoria y de los fragmentos.
- **Cada cambio del catálogo reclasifica todas las no cerradas** (~0,25 $) → asumible. El límite del `.bat` lo acota.
- **Idioma**: la documentación no dice si Jev trabaja bien en español → el ensayo lo comprueba con convocatorias en castellano y catalán.

## Migration Plan

1. `pg_dump` de la base de ingesta (`backup_oceano_azul.bat`).
2. El usuario ejecuta `migrations/018_convocatoria_procedimiento.sql`.
3. En la base de la plataforma, el usuario crea un rol de solo lectura con `SELECT` sobre `procedimiento` y `fase_procedimiento`, y rellena `PLATAFORMA_DB_*` en `.env`.
4. Ensayo: `python sugerirProcedimiento.py --ensayo sugerencias.csv --limite 30`, para revisar el CSV con el usuario.
5. Primera pasada con escritura y `--limite`, y después se activa el paso en `ejecutar_ingesta.bat`.

**Vuelta atrás**: quitar el paso del `.bat`. Si hace falta, `DROP TABLE convocatoria_procedimiento` y restaurar el CHECK de etapa de la migración anterior (solo si no hay errores con etapa `procedimiento`). Nada más depende de la tabla.

## Open Questions

- Cómo y dónde mostrará la plataforma la sugerencia (pre-relleno del selector, porcentajes visibles, umbral). Es un cambio en `plataforma_IDR` y no afecta a lo que guarda el robot.
- Pasar a `typesafe/jev-1.14` o `jev-latest` más adelante. Es cambiar una constante y reclasificar.
