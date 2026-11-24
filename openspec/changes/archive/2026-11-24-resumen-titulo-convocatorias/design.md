# Design

## Context

- **`clasificarBloques.py`** ya resuelve el mismo tipo de problema, y esta tarea copia su forma:
  - Ollama local con salida JSON forzada (`format` con esquema), `temperature 0` y `think: False`;
  - 8 peticiones en paralelo, lotes con commit por lote;
  - `[AVISO]` y código 0 si Ollama no está;
  - errores por elemento con tope de 3 intentos;
  - `--ensayo CSV` en sesión de solo lectura.
- **`keywords/bloques.py`** tiene la parte de Ollama reutilizable: `OLLAMA_URL`, `OllamaNoDisponible` y `comprobar_ollama(modelo, url)`. El prompt y el catálogo de bloques viven solo ahí. Ese módulo también va en la imagen docker (lista blanca de `.dockerignore` y `COPY`).
- **El UPSERT de `datBBDD.py`** inserta y actualiza una lista explícita de columnas (`ON CONFLICT (id) DO UPDATE SET …`). Las columnas nuevas no aparecen, así que la ingesta no las pisa. `created_at` solo se fija al insertar.
- **`ingest_documentos.py`** solo procesa documentos de convocatorias `Abierta` y canónicas que aún no tienen fragmentos y que no tienen 3 errores `documento` pendientes ni uno descartado. Las convocatorias que no están abiertas nunca tendrán fragmentos.
- **`trg_conv_updated_at`** pone `updated_at = NOW()` en cualquier UPDATE de `convocatorias`.

## Goals / Non-Goals

**Goals:**
- Que el día del despliegue todas las convocatorias nuevas tengan título y resumen en 1–2 días como mucho, sin ralentizar la ingesta.
- Que sea seguro por construcción: sin `--desde` no se ejecuta, nunca sobrescribe y nunca toca las convocatorias anteriores al corte.

**Non-Goals:**
- Medir la calidad del resumen con una evaluación formal (como `evaluacion-estandarizacion`). Se valida leyendo a mano el CSV del ensayo.
- Compartir un cliente de Ollama genérico entre tareas.

## Decisions

### 1. Columnas en `convocatorias`, no una tabla aparte
Decidido con el usuario. Son 3 columnas TEXT que admiten NULL, más un CHECK de que las tres están vacías o rellenas a la vez. Así el dashboard las lee sin JOIN. La razón que llevó a la 009 a una tabla aparte (que el UPSERT reescribe las filas) no aplica aquí, porque el UPSERT solo toca sus columnas. No guardamos tokens, coste ni hash de entrada: es local y no se regenera. `resumen_version` basta para la trazabilidad.

- *Alternativa*: tabla `convocatoria_resumen` con estado y error. Se descartó: los errores ya van a `errores_procesamiento` y el estado es simplemente "tiene `titulo` o no".

### 2. "Nueva" = `created_at >= --desde`, y `--desde` obligatoria
`created_at` es cuándo entró la convocatoria en nuestra base, que es lo que significa "las nuevas que entren". `--desde` es obligatoria para que un lanzamiento a mano sin argumentos no mande al modelo las ~cientos de miles de convocatorias históricas. En el `.bat`, `RESUMEN_DESDE` es el día anterior al despliegue (incluye las de ayer) y no se cambia después.

- *Alternativas*:
  - `fecha_recepcion`: es la fecha de BDNS, no la de entrada. Un `convocatoriasFecha.py` de fechas antiguas no las haría "nuevas", lo cual sería coherente, pero el usuario pidió "las que entren".
  - Un `id` de corte, como `BLOQUES_DESDE_ID`: `convocatorias.id` es el id de BDNS, que no crece necesariamente con la fecha de entrada.
- Consecuencia aceptada: si alguien carga con `convocatoriasFecha.py` un rango antiguo después del despliegue, esas convocatorias también se resumen, porque entraron después del corte.

### 3. Nunca sobrescribir: guarda en el propio UPDATE
`UPDATE convocatorias SET titulo, resumen, resumen_version … FROM (VALUES …) WHERE c.id = v.id AND c.titulo IS NULL`. Aunque haya dos ejecuciones a la vez, la segunda no pisa la primera. La selección de pendientes ya filtra `titulo IS NULL`, pero la condición del UPDATE es lo que garantiza la regla.

### 4. Esperar a los documentos, con un plazo de 2 días
Como el resumen es definitivo, generarlo con solo metadatos el día en que la convocatoria entra, cuando sus documentos se ingieren unas horas o un día después (por el tope `MAX_DOCS`, o porque sus fragmentos aún no tienen bloque por `LIMITE_BLOQUES` u Ollama apagado), lo dejaría pobre para siempre. Una convocatoria está lista si se cumple cualquiera de estas condiciones:

```
c.estado_vigencia <> 'Abierta'                       -- la ingesta no procesa sus documentos
OR c.created_at < now() - interval '2 days'          -- plazo de espera cumplido
OR ( NOT EXISTS (documento con url, sin fragmentos y sin ningún error 'documento')
     AND NOT EXISTS (fragmento suyo con bloque IS NULL) )
```

`ESPERA_DIAS = 2` es una constante del módulo. No es configurable: es un valor fijo de la política.

- *Alternativas*:
  - Resumir sin esperar: más simple, pero empeora justo las convocatorias abiertas, que son las que importan.
  - Esperar sin plazo: una convocatoria con un documento que falla siempre no se resumiría nunca.

### 5. Entrada: metadatos + comienzo de los bloques `objeto`, `beneficiarios` y `cuantia`
**Metadatos.** Una sola consulta por lote reúne los metadatos:
- de `convocatorias`: `descripcion`, presupuesto, fechas, `text_inicio`, `text_fin`, `abierto_indefinido`, `estado_vigencia`;
- de `organos`: `nivel1`, `nivel2` y `nivel3`;
- de `catalogo_items`: los nombres de la finalidad y de los arrays de beneficiarios, sectores, regiones e instrumentos, con `unnest`.

**Fragmentos.** Una segunda consulta trae los fragmentos de esos tres bloques, ordenados por `documento_id` y `orden`. Por bloque se concatena texto hasta `MAX_TEXTO_BLOQUE` (≈1.500 caracteres, espacios colapsados). En total son unos 4.500 caracteres más los metadatos, dentro de `num_ctx 4096` del modelo de 4B.

- Se eligen esos tres bloques porque son los que responden qué se subvenciona, quién puede pedirlo y cuánto. `plazos_presentacion` no aporta más que las fechas estructuradas.
- *Alternativa*: mandar todo el documento. No cabe en el contexto del modelo de 4B y diluye el resumen.

### 6. Módulo `keywords/resumen.py`; Ollama reutilizado de `keywords/bloques.py`
En `keywords/resumen.py` viven:
- `INSTRUCCIONES` (prompt fijo al principio, para que Ollama reutilice la caché del prefijo);
- `ESQUEMA_LLM` (`{"titulo": string, "resumen": string}`, obligatorios);
- `VERSION_PROMPT`, `MODELO_LLM` (env `RESUMEN_MODELO`, por defecto el mismo modelo que bloques) y `version()` → `resumen-<prompt>-<modelo>`;
- `entrada(meta, fragmentos)`, que arma el mensaje;
- `resumir_llm(meta, fragmentos)`, que llama a Ollama con `temperature 0`, `num_predict ≈ 300` y `think: False`;
- `normalizar(salida)`: recorta el título a ≤ 90 caracteres por palabra completa, colapsa espacios y lanza `ValueError` si el título o el resumen quedan vacíos.

Importa `OLLAMA_URL`, `OllamaNoDisponible` y `comprobar_ollama` de `keywords/bloques.py`, así que no duplica la comprobación del servidor.

- *Alternativa*: extraer un `keywords/ollama.py` común. Es más limpio, pero obliga a tocar `bloques.py` y la lista blanca y el `COPY` de la imagen docker. Esta tarea no lo necesita. Si aparece una tercera tarea con Ollama, se hace entonces.

### 7. Tarea `resumirConvocatorias.py`, calcada de `clasificarBloques.py`
- Opciones: `--desde` (obligatoria), `--limite`, `--lote` (50), `--hilos` (8), `--codigo` (una convocatoria, para pruebas, sin saltarse el corte) y `--ensayo CSV`.
- Recorre las pendientes y listas por `id`, en lotes, con commit por lote. Excluye las que tienen 3 o más errores `resumen` pendientes (`SQL_EXCLUIDOS`, como en bloques).
- Usa dos conexiones, como `clasificarBloques`: `conectar_transaccional()` para las escrituras y `conectar()` (autocommit) para `Ejecucion`.
- Inyecta `resumir` y `comprobar` en `ejecutar()` para los tests, sin Ollama ni base.
- `[AVISO]` y código 0 si Ollama no está o cae a mitad, como en bloques.
- Una línea de log por lote.

### 8. Errores: etapa `resumen` y `Ejecucion.resolver_resumenes()`
- La migración 013 añade `resumen` al CHECK de etapa, igual que la 012 añadió `bloque`.
- `registrar('resumen', e, convocatoria_id=…, codigo_bdns=…, contexto={modelo, version})`.
- `resolver_resumenes()` pasa a `resuelto` los pendientes cuya convocatoria ya tiene `titulo`. No hace falta "descartar": `convocatoria_id` tiene `ON DELETE SET NULL`. Los huérfanos se dejan como están.
- No se añade a `ETAPAS_REPROCESABLES`: volver a pedir la convocatoria a BDNS no arregla un resumen.

### 10. Objetivo con citas, en la misma llamada (migración 015)
Añadido el 2026-11-17 a petición del usuario, tomando como modelo el «crear resumen convocatoria» de la plataforma oceano (`resumen_convocatoria_v1`: `objetivos` con `objetivos_citas` a fragmentos numerados; un elemento sin cita se descarta).
- **Fuente**: solo los fragmentos de las bases, que el modelo ve numerados `[F1]`… (`resumen.seleccion()`: orden de `BLOQUES_ENTRADA`, tope por bloque). Sin fragmentos o sin cita válida → NULL. El usuario descartó caer a los datos de BDNS: sin bases el modelo solo parafrasearía el título.
- **Esquema**: `objetivo TEXT` y `objetivo_fuentes BIGINT[]` (ids de `documento_chunks`), con `chk_conv_objetivo`. Sin FK, por ser un array: si los fragmentos se vuelven a trocear, los ids dejan de existir, y se acepta porque solo documentan de dónde salió.
- **Misma llamada**: un campo más en el JSON (`objetivo`, `objetivo_citas`) y `num_predict` de 300 a 500. Una llamada aparte duplicaría el tiempo de GPU del paso. El riesgo es que un modelo de 4B cite mal; se mide en el ensayo (el CSV trae `texto_citado`).
- `VERSION_PROMPT` pasa a `"3"`; con esa versión no se ha generado nada todavía.

### 11. El LLM de la estandarización en lugar de Ollama local (2026-11-17)
Sustituye lo que §6–§8 y el Context dicen de Ollama. El usuario decidió dejar de ejecutar modelos en local para estos textos. Tras el ensayo con `qwen3:4b` (v4: 3 de 16 citas en un fragmento que no dice la finalidad, objetivos con palabras en catalán, títulos con los sectores de BDNS en vez del título oficial), el mismo ensayo con `deepseek/deepseek-v4.1-flash` dio 33/33 sin errores, ninguna cita dudosa y los títulos correctos, por ~0,04 $ y ~35 s.
- **Un solo cliente**: `llm_estandarizador.peticion()` (json_schema estricto, `usage`, clave tapada en los errores) sale de `_openrouter()` y la usan la estandarización y el resumen. Cada llamador decide reintentos y qué es fallo. `resumen.cargar_config()` reutiliza `llm_estandarizador.cargar_config()` (mismas variables y `.env`); sin `RESUMEN_MODELO`.
- **Errores**: red, 429 y 5xx tras 2 intentos → `ServicioNoDisponible` (aviso, código 0, nada registrado, como antes con Ollama apagado). 401/402/403 → `AccesoDenegado` (código 1: la clave o el crédito hay que arreglarlos). El resto → fallo de la convocatoria (etapa `resumen`).
- **Sin `simulado`**: escribiría textos falsos definitivos.
- **Sin `max_tokens`**: el modelo razona; con 1000 de tope, 12 de 33 respuestas llegaron vacías (`finish_reason='length'`). `peticion()` da `ValueError` si el contenido viene vacío.
- **Entrada**: `MAX_TEXTO_BLOQUE` de 1500 a 4000 (el tope venía del contexto de 4096 del modelo local). `VERSION_PROMPT = "5"`.
- **Coste**: ~0,0012 $ por convocatoria; el log de cada ejecución da tokens y coste. El ensayo también paga.
- `clasificarBloques.py` sigue con Ollama: fuera de este cambio.

### 12. Objetivo siempre, con su origen (migración 016, 2026-11-17)
Sustituye la regla de §10 «sin bases o sin cita, NULL». En la primera prueba real 10 de 20 convocatorias resumidas quedaron sin objetivo: todas sin fragmentos (pendientes e indefinidas, cuyos documentos no procesa la ingesta, y abiertas que pasaron la espera de 2 días con la carga diaria parada). El usuario quiere que siempre lo tengan.
- **Origen**: `objetivo_origen` `bases` (con citas en `objetivo_fuentes`) o `bdns` (del título oficial y la finalidad, sin fuentes). El usuario final distingue uno de otro, como con el origen de las fechas (migración 014). El prompt (v6) pide el de BDNS cuando no hay bases o no dicen la finalidad; `_objetivo()` decide el origen por las citas válidas.
- **Las bases llegan después**: pasada del objetivo antes de la de nuevas (lo que se resume en esta ejecución no se repite en la misma). Rehace solo el objetivo; el título y el resumen siguen siendo definitivos. Misma llamada y mismo prompt (un poco más de salida, pero un único prompt y una única versión). El UPDATE nunca cambia un `bdns` por otro.
- **Sin bucle**: un objetivo `bdns` con fragmentos dados se registra como error `objetivo` y la pasada respeta el tope de 3; así una convocatoria cuyas bases no dicen la finalidad se intenta como mucho 3 veces. Etapa propia porque `resolver_resumenes()` cierra los `resumen` en cuanto hay título. `resolver_objetivos()` cierra los `objetivo` cuando el objetivo es de las bases, o de BDNS sin fragmentos que citar.
- **Espera**: se mantienen los 2 días (decisión del usuario); con la pasada del objetivo, una abierta resumida sin bases lo recupera cuando se ingieren.
- **Coste**: una llamada más por convocatoria cuyas bases llegan tarde (~0,0012 $).

### 9. Paso en `ejecutar_ingesta.bat`
Paso 6/7 `resumirConvocatorias`, entre `clasificarBloques` (comparten GPU y necesita los bloques ya puestos) y `estandarizarConvocatorias`. Variables:
- `RESUMEN_DESDE` (fecha fija del despliegue menos un día);
- `LIMITE_RESUMEN` (1000).

El paso de estandarización pasa a ser el 7/7.

## Risks / Trade-offs

- [El modelo de 4B se inventa datos (cuantía, plazo)] → El prompt prohíbe mencionar lo que no está en la entrada y los metadatos van como campos explícitos. Antes de activar el paso, ensayo de 50–100 convocatorias con `--ensayo` y lectura a mano. Si sale mal, se sube `VERSION_PROMPT` o se cambia `RESUMEN_MODELO` antes de desplegar.
- [Resumen pobre y definitivo para las convocatorias que se resumen solo con metadatos] → Se reduce con la espera de la decisión 4. Lo que quede pobre se acepta: el usuario decidió no regenerar.
- [Una convocatoria `Pendiente` que se abre días después] → Se resume sin esperar a sus documentos, porque no está `Abierta`. Se acepta para no complicar la regla.
- [`updated_at` cambia al guardar el resumen] → Hoy nada del robot depende de `updated_at`. Se documenta en la migración.
- [Coste por convocatoria en OpenRouter] → ~0,0012 $ con el modelo flash; `LIMITE_RESUMEN` acota cada ejecución y el log da el coste.
- [Datos de la convocatoria a un servicio externo] → Son datos públicos de BDNS y sus bases, los mismos que ya envía la estandarización.
- [El modelo cita fragmentos que no dicen la finalidad, o no cita] → Las citas se validan contra los fragmentos dados y, sin cita, no se guarda el objetivo. La calidad de las citas se revisa en el ensayo (columna `texto_citado`).
- [Depende de `llm_estandarizador`] → Solo de `Config`, `cargar_config()`, `peticion()`, `ErrorHTTP` y `ConfigInvalida`.

## Migration Plan

1. `pg_dump -U postgres oceano_azul > backup.sql`.
2. `psql -U postgres -d oceano_azul -f migrations/013_convocatorias_resumen.sql`. Añade las columnas (instantáneo: admiten NULL y no tienen default), el CHECK de coherencia (todas las filas lo cumplen) y la etapa `resumen`, con un `DO $$` de verificación.
2b. `psql -U postgres -d oceano_azul -f migrations/015_convocatorias_objetivo.sql` (objetivo y objetivo_fuentes, con `chk_conv_objetivo`).
3. Ensayo: `python resumirConvocatorias.py --desde <corte> --limite 100 --ensayo resumen.csv`, y leerlo.
4. Poner `RESUMEN_DESDE=<día del despliegue − 1>` en `ejecutar_ingesta.bat`.
5. **Vuelta atrás**: quitar el paso del `.bat` y ejecutar:
   ```sql
   ALTER TABLE convocatorias DROP CONSTRAINT chk_conv_resumen,
       DROP COLUMN titulo, DROP COLUMN resumen, DROP COLUMN resumen_version;
   ```
   Después, restaurar el CHECK de etapa sin `resumen` (solo si no hay filas con esa etapa), igual que en la vuelta atrás de la 012.
