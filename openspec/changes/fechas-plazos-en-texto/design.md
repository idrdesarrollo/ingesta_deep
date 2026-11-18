# Design

## Context

- **`keywords/resolucion_fechas.py` es el único dueño del análisis de fechas.**
  - Lo usan dos sitios con la misma función, `resolver_fechas(json_, fecha_recepcion, ahora=None)`:
    - `datBBDD._fila_upsert` (fase 2 de la carga);
    - `updateConvoca.estado_actual`, que recalcula el estado de las `Abierta` y `Pendiente` con las fechas ya guardadas.
  - No tiene tests propios: solo los 4 de estado en `tests/test_update_convoca.py`.
- **La gramática de duración está repetida en cuatro regex** con huecos distintos: `_RE_X_DIAS`, `_RE_MESES_PUBLICACION`, `_RE_DIAS_INICIO` y `_RE_MESES_INICIO`.
  - **`_RE_X_DIAS`:** solo cifras y «días» en castellano. Exige «publicaci» y no admite «desde **el** día siguiente».
  - **Números en letra:** solo los meses los admiten, y solo hasta «doce» (`_NUMEROS_PALABRA`).
  - **Regla «día siguiente»:** `_RE_DIA_SIGUIENTE` casa con «siguiente…publicaci» y hace de último recurso. Por eso un plazo que no se entiende acaba como fin = recepción + 1.
- **Lo que se guarda:**
  - `fecha_recepcion`, `fecha_inicio_solicitud`, `fecha_fin_solicitud`, `text_inicio`, `text_fin`, `abierto_indefinido` y `estado_vigencia`;
  - pero no si cada fecha vino de BDNS o se estimó: `finEsEstimado` se calcula y se descarta.
- **Quién depende de las fechas y el estado:**
  - el scoring y el embedding no;
  - `ingest_documentos.py` y la estandarización solo trabajan con las `Abierta`;
  - `resumirConvocatorias.py` usa el estado para decidir si espera a los documentos.
- **`updateConvoca.py` solo mira las `Abierta` y `Pendiente`.** Una convocatoria cerrada o `SinDatos` por error no se corrige nunca sola.

## Goals / Non-Goals

**Goals:**
- Una sola gramática de duración, a la que añadir una palabra o una forma nueva en un solo sitio.
- Que la firma y el diccionario que devuelve `resolver_fechas()` no cambien.
- Que ningún texto que hoy se resuelve bien cambie de resultado sin que se vea antes en una comparación.

**Non-Goals:**
- Reescribir la clasificación de textos nulos (`_RE_NULA`) o de hechos (`_RE_EVENTO`): se reutilizan tal cual.
- Cambiar la regla «día siguiente» para los textos sin duración: sigue dando recepción + 1.

## Decisions

### D1. Un reconocedor de duración y un clasificador de referencia, en vez de cuatro regex
- **Normalización del texto antes de buscar:** minúsculas, sin tildes (NFKD, quitando las marcas) y espacios colapsados. El texto guardado no cambia.
- **Duración** (`_duracion`):
  - Una regex única: número, cifra opcional entre paréntesis («quince (15)», «10 (diez)») y unidad (días, `hábiles`/`naturales` sueltos, meses o años).
  - Una tabla de números en letra en las tres lenguas: del 1 al 30 y las decenas hasta 90, con las compuestas habituales («veintiuno», «vint-i-u», «vinte e un»).
  - Si hay letra y cifra, manda la cifra.
  - Los ordinales van en otra rama de la misma función: «15º», y de «décimo» a «trigésimo», «desè», «quinzè», «vintè».
  - Devuelve `(n, unidad, hábiles, posición final)` o `None`.
- **Referencia** (`_referencia`):
  - Se busca en el texto que hay **después** de la duración. Así «Finalizados los 20 días… desde la publicación» no toma «finalizados» como el hecho.
  - Gana la primera palabra que aparece de estas listas:
    - publicación: «publicaci», «anuncio», «extracto», «convocatoria», «boletín», «bop», «boe», «diari», «butlletí»;
    - inicio: «inicio», «inici», «comienzo»;
    - otro hecho: «notificaci», «finalizaci», «celebraci», «realizaci», «matricul», «alta», «incorporaci», «cumplimi»…
  - Si no aparece ninguna, no hay referencia.
- **Por qué:** añadir «quince» o «dies» a cuatro regex distintas repite el error que causó esto, porque cada una tiene ya huecos diferentes.
- **Alternativas descartadas:**
  - **Parchear cada regex:** más corto hoy, pero deja las cuatro gramáticas divergiendo.
  - **Una librería (`dateparser`):** no entiende «15 días hábiles desde la publicación» ni sabe la fecha de recepción. Añade una dependencia a la ruta caliente de la ingesta.
  - **El LLM local:** la ingesta no puede depender de Ollama, y el resultado tiene que ser determinista y probarse con tests.

### D2. Orden de resolución dentro de `resolver_fechas()`
Para cada campo que BDNS deja vacío, se prueba en este orden:
1. Texto nulo (`_RE_NULA`) o igual a la descripción: sin fecha (como hoy).
2. Fecha explícita. Va antes que el filtro de hechos: hoy `_RE_EVENTO` casa con «presupuest» y descarta «Hasta el 31/12/2026 o hasta agotar el presupuesto» (28 convocatorias sin fin por eso).
3. Texto de otro hecho (`_RE_EVENTO`) sin fecha explícita: sin fecha.
4. Duración u ordinal, con la base que manda la referencia (ver spec). Si la referencia es «otro hecho», sin fecha y **se para aquí**.
5. «Día siguiente», solo si no hubo duración ni ordinal.

Detalles:
- **El inicio se resuelve primero**, porque el fin puede usarlo como base. En `text_inicio` una duración solo se usa si va tras «transcurrid», «tras», «pasad» o antes de «después de» (una espera), y se cuenta desde la recepción. En la base, 393 `text_inicio` traen la duración del plazo entero («15 días hábiles a partir del día siguiente…»): aplicarla movería el inicio al final del plazo. En esos casos el paso 4 se salta y sigue el 5.
- **Fechas explícitas:** se añaden el formato `AAAA-MM-DD` y los meses que faltan, en el mismo `_parse_fecha_texto`. `_RE_FECHA_TEXTO` y `_RE_MES_ANO` se construyen desde las claves de `_MESES`, para no repetir la lista.
- **Hábiles × 1,4 redondeado hacia abajo**, como hoy, en un solo sitio.

### D3. Recalcular sin pedir nada a BDNS
**Candidatas** (con `text_fin`):
- **fin NULL**, sea cual sea el texto: cubre también las fechas ISO, los meses nuevos y el caso del presupuesto;
- **fin = recepción + 1** con duración u ordinal en el texto (según `_duracion`, no según una regex de SQL, para que el criterio sea exactamente el del analizador).

**Por qué esa huella basta:**
- **Fin NULL:** BDNS no tenía fecha de fin, así que cualquier estimación nueva es segura.
- **Fin = recepción + 1 con una duración en el texto:** es lo que producía la regla «día siguiente» de último recurso. Que BDNS dé justo esa fecha con un texto de «15 días» es posible, pero muy raro.

**Cálculo.**
- Se monta el mismo diccionario que `updateConvoca.estado_actual`, pero con `fechaFinSolicitud = None`.
- `fechaInicioSolicitud` es la guardada; si está vacía, se reestima desde `text_inicio`.
- Se llama a `resolver_fechas()` con `ahora = datetime.now()`.

**Alternativas descartadas:**
- **Volver a pedir las ~2.160 a BDNS** con `procesar_convocatorias` en modo `Reproceso`, que era la idea inicial:
  - unos 20 minutos de peticiones, y además rehace documentos, scoring y embedding de cada una para llegar a las mismas fechas;
  - mezcla cambios de BDNS que no tienen que ver, y que son el alcance de `revision-bdns-y-anuncios`.
- **Que `updateConvoca` reestime cada día las `Cerrada` y `SinDatos`:** sin saber qué fechas son de BDNS, reescribiría fechas buenas.

### D4. El origen de cada fecha se guarda (migración 014)
Decidido con el usuario el 2026-11-12. El ensayo mostró que, de las 2.227 que cambian, solo 23 tienen la fecha escrita en el texto. El resto es un cálculo: la publicación se aproxima con la recepción, los hábiles con × 1,4, y la falta de referencia con el inicio. El usuario final toma decisiones con esas fechas, así que tiene que saber cuáles son aproximadas.
- **Columnas:** `fecha_inicio_origen` y `fecha_fin_origen` en `convocatorias`, `TEXT` con `CHECK (… IN ('bdns', 'texto', 'calculada'))`. NULL si no hay fecha.
  - Junto a cada fecha y no en un JSON, para que el panel y los filtros las lean sin más.
  - Sin `CHECK` de coherencia fecha/origen: las filas existentes tienen el origen vacío hasta el relleno de D6, y `updateConvoca` las actualiza mientras tanto. Puede añadirse en una migración posterior.
- **Regla (la del usuario):** si BDNS da inicio y fin, se usan esas dos. Solo se calcula la que BDNS deja vacía (una o las dos), y una fecha de BDNS nunca se sustituye.
- **`resolver_fechas()`:** devuelve `inicioOrigen` y `finOrigen` en lugar de `inicioEsEstimado` y `finEsEstimado`, que no usaba nadie y además medían cosas distintas (en el fin contaba como estimada una fecha escrita en el texto; en el inicio, no).
- **Escritores:** `datBBDD` (UPSERT, insert y update) y `scripts/recalcular_plazos.py`. `updateConvoca` solo cambia el estado y no los toca.
- **Numeración:** 014, porque la 013 es del resumen en su rama. `revision-bdns-y-anuncios` también numera 013: al retomarlo, pasa a 015.

### D6. Origen de las fechas ya guardadas, sin pedir nada a BDNS
- **Por qué se puede deducir:** todas las convocatorias de la base se crearon desde el 2026-09-16 (`created_at`), con el analizador de `63b12f6` (2026-09-15). Hasta este cambio (`ee31e90`) no cambió cómo calcula las fechas, solo cómo compara el estado. Una fecha que ese analizador calculó es justo la que saca de los textos.
- **Regla, para cada fecha guardada con el origen vacío:**
  - se calculan las fechas que salen solo de los textos, con el analizador anterior (cargado de `ee31e90` con `git show`) y con el actual. Para el fin, la base es el inicio guardado si es de BDNS, como en la carga;
  - si la fecha guardada coincide con alguna: `texto`, si el analizador actual la encuentra escrita en el texto, y `calculada` en otro caso;
  - si no coincide con ninguna: `bdns`.
- **El orden importa:** primero el inicio y después el fin. Una fecha de fin `bdns` no es candidata de D3, aunque sea recepción + 1.
- **Error posible y su dirección:** una fecha de BDNS que coincide por casualidad con la calculada sale `calculada`, y el panel la mostraría como aproximada sin serlo. Es la dirección segura. La contraria (una calculada marcada `bdns`) solo pasaría con una fecha que haya calculado un analizador más antiguo que `63b12f6`, y no hay filas anteriores al 2026-09-16.
- **Comprobación:** antes de `--aplicar`, una muestra al azar de 200 convocatorias con fecha se compara contra el detalle de BDNS (solo lectura).
- **Alternativa descartada:** pedir a BDNS las 8.151. Es exacto pero son más de una hora de peticiones para lo que la regla resuelve sin red. La muestra mide si hace falta.

### D5. `scripts/recalcular_plazos.py`: ensayo por defecto
- **Ubicación:** `scripts/`, porque es de una vez. Corre en el `.venv`, sin dependencias nuevas.
- **Uso:**
  - `--csv RUTA` es obligatoria. Sin `--aplicar` es un ensayo (`SET default_transaction_read_only = on`).
  - Con `--aplicar` escribe y deja el mismo CSV con los valores anteriores, que sirve para deshacer.
  - `--codigo` sirve para probar con una sola convocatoria.
- **Escritura:**
  - Usa `conectar_transaccional()`, con un `UPDATE … FROM (VALUES …)` y un commit por lote de 500.
  - El UPDATE exige `fecha_fin_solicitud IS NOT DISTINCT FROM` el valor leído, para no pisar una fila que la ingesta haya cambiado mientras tanto.
  - `trg_conv_updated_at` actualizará `updated_at`. Es lo esperado.
- **Errores:** un fallo en una fila se registra con `Ejecucion(db, 'recalcularPlazos')` y etapa `cierre`, como hace `updateConvoca`, y se sigue con la siguiente.
- **Al final:** imprime el recuento por transición de estado («Cerrada → Abierta: N»).

## Risks / Trade-offs

- **Un texto que hoy sale bien cambia con el analizador nuevo** → antes de tocar el código se guarda la salida actual de `resolver_fechas()` para las 8.151 convocatorias (CSV en solo lectura). Después se compara con la nueva: las diferencias fuera de las candidatas se revisan una a una.
- **«Sin referencia» da fecha a un texto que no es un plazo** → solo cuenta si hay número y unidad juntos (no «10» suelto ni «un plazo de…»). La comparación anterior lo deja a la vista.
- **«un», «set» o «once» como palabra normal** → el número solo vale pegado a la unidad, o con la cifra entre paréntesis en medio.
- **Hábiles × 1,4 no es exacto** → una convocatoria puede cerrarse un par de días antes o después de lo real. Ya pasaba; no empeora.
- **Ola de reabiertas** → la ingesta de documentos, los bloques y la estandarización reciben de golpe las que vuelven a `Abierta` (cientos, se sabrá en el ensayo). Los `LIMITE_*` de `ejecutar_ingesta.bat` las reparten en varios días.
- **Conflicto con `revision-bdns-y-anuncios`** → ese cambio pendiente también numera su migración como 013, que ya es del resumen; este usa la 014. Hay que renumerarlo (015) cuando se retome.
- **Código desplegado antes que la migración** → el UPSERT escribiría en columnas que no existen y la carga fallaría. La migración 014 va antes de desplegar el código (y antes de la siguiente carga diaria si `ejecutar_ingesta.bat` corre desde esta carpeta).
- **El origen no llega aún al usuario final** → el panel y la ficha estandarizada no son de este cambio. Hasta que lo lean, la columna existe pero no se muestra.

## Migration Plan

1. Rama `fechas-plazos-en-texto`. El trabajo del resumen sigue en su rama, sin commit: antes de crearla, decidir con el usuario si se hace commit de ese trabajo o se deja aparte.
2. Código y tests.
3. `pg_dump` y migración 014, con la aprobación del usuario. Desde ese momento la carga diaria puede usar el código nuevo y guarda bien las convocatorias nuevas, con su origen.
4. Ensayo del recálculo con origen, muestra contra BDNS, revisión del CSV con el usuario y `--aplicar` con su aprobación.
5. Vuelta atrás:
   - del código: revertir el commit;
   - de los datos: el CSV de `--aplicar` tiene los valores anteriores (o el `pg_dump`);
   - del esquema: `ALTER TABLE convocatorias DROP COLUMN fecha_inicio_origen, DROP COLUMN fecha_fin_origen` (no hay nada que dependa de ellas).

## Open Questions

- `CHECK` de coherencia entre cada fecha y su origen, en una migración posterior al relleno.
