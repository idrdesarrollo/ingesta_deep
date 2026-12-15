# Design

## Context

Ver proposal.md (Why).

**Estado actual del código:**
- `keywords/datBBDD.procesar_lote()` guarda por fases:
  0. filtro de las ya existentes (`Recientes`);
  1. descarga;
  2. preparación;
  3. UPSERT;
  4. documentos;
  5. scoring;
  6. embedding;
  7. cierre de errores.

  Cada fase es una sentencia por lote, con `_fase` como reintento convocatoria a convocatoria. La spec `insercion-por-lotes` exige que el número de sentencias por lote no dependa de su tamaño.
- `scorer.guardar_lote()` siempre crea una versión nueva de `scoring_results`, con V9 provisional y pendiente. `_embeber` siempre recalcula.
- `updateInfo.py` ya llama a `procesar_convocatorias(..., 'UPDATE', ...)` y marca `Cerrada` lo que vuelve `no_existe` o `no_canonica`.
- `ETAPAS_REPROCESABLES` (`keywords/registro_errores.py`) es la única lista de etapas reprocesables. La usan `cerrar_pendientes` y `reprocesarErrores.py`.
- `keywords/registro_errores.py` está en la imagen docker de la ingesta (`.dockerignore`, lista blanca). `datBBDD.py` no.

**Comprobado el 2026-11-06:**
- Dos peticiones seguidas del detalle de la convocatoria 934425 dan el mismo JSON y la misma huella.
- El detalle trae `anuncios` (`numAnuncio`, `titulo`, `tituloLeng`, `texto` en HTML, `textoLeng`, `url`, `cve`, `desDiarioOficial`, `datPublicacion`) y no trae `numeroConvocatoria`.
- Trae campos que no se guardan: `fondos`, `mrr`, `urlAyudaEstado`, `sectoresProductos`.

**Datos del 2026-11-24** (consulta de solo lectura):
- 8.356 convocatorias: 920 `Abierta`, 74 `Pendiente`, 154 `Indefinida`, 256 `SinDatos` y 6.952 `Cerrada`.
- De las cerradas, 3.558 tienen el fin en los últimos 90 días. De esas, 1.870 tienen el fin dado por BDNS y 1.688 calculado o sacado del texto (`fecha_fin_origen`, migración 014).
- `ejecutar_ingesta.bat` tiene 8 pasos, con `reprocesarErrores` como 2/8.
- 238 convocatorias resumidas. 174 tienen objetivo con fuentes, 250 citas en total, y ninguna apunta a un fragmento que no exista.
- `resumirConvocatorias.py` solo escribe en las que tienen `titulo IS NULL` (o el objetivo pendiente), y la columna `objetivo_fuentes` es un `BIGINT[]` sin clave foránea.

## Goals / Non-Goals

**Goals:**
- Una revisión diaria acotada (por el tope y la cadencia) que solo gaste scoring, V9 y embedding en lo que BDNS cambió.
- Que una huella guardada signifique siempre «esta versión de BDNS está entera en la base de datos».
- Mantener la spec de pocas sentencias por lote.

**Non-Goals:**
- Usar los anuncios en la estandarización, en los fragmentos o para deducir fechas.
- Reprocesar un documento cuya url no cambia pero sí su `datMod`.
- Guardar `fondos`, `mrr`, `urlAyudaEstado` o `sectoresProductos`. Sí cuentan en la huella.
- Volver a puntuar cuando cambia la configuración de scoring o el modelo de embedding. Para forzarlo basta con vaciar la huella.
- Rehacer el resumen cuando cambia el prompt, el modelo o un dato que no sea clave (regiones, sectores, órgano, estado de vigencia).

## Decisions

### D1. Huella del JSON completo, no comparar campo a campo
**Qué:**
- `bdns_hash = sha256(json.dumps(dat sin 'advertencia', sort_keys=True, ensure_ascii=False, separators=(',', ':')))`.
- Lo calcula una función de `datBBDD` justo después de la descarga.

**Por qué:**
- Recoge cualquier cambio de BDNS, también en anuncios, documentos y campos que no se guardan, sin mantener una lista de campos.
- Si sobra algún cambio, el coste es solo procesar de más; nunca se pierde un dato.

**Alternativa descartada:** comparar las columnas guardadas con lo descargado. No ve los anuncios ni los documentos, y obliga a mantener otra lista de campos que acabaría desincronizada.

### D2. La huella se escribe al final y el UPSERT la vacía
**Qué:**
- El UPSERT pone `bdns_hash = NULL`.
- Una sentencia final por lote escribe la huella solo de las convocatorias con resultado `ok` completo: UPSERT, documentos, anuncios, scoring y embedding.

**Por qué:** si el scoring o el embedding fallan después del UPSERT, la convocatoria queda sin huella y la siguiente carga la procesa entera. Esto es lo que exige el requisito «Convocatorias sin cambios en BDNS». También cubre un caso raro: que BDNS vuelva a la versión de la huella antigua cuando ya se había guardado otra a medias.

**Alternativa descartada:** escribir la huella en el UPSERT. Una huella marcaría como completa una versión cuyo scoring o embedding no se llegó a guardar.

### D3. Atajo «sin cambios» dentro de `procesar_lote`, para todas las tareas
**Qué:**
- Después de la descarga (fase 1b), una consulta por lote: `SELECT id, bdns_hash FROM convocatorias WHERE id = ANY(%s)`.
- Las convocatorias con la huella igual salen de las fases 2 a 6. Quedan con resultado `ok` y se cierran sus errores reprocesables como `resuelto`.
- Al final de cada lote se imprime `[lote] sin cambios: N de M`.

**Por qué en todas las tareas:**
- `convRecientes` ya omite las existentes, así que ahí no cambia nada.
- En `reprocesarErrores`, D2 garantiza que una convocatoria con un fallo posterior al UPSERT no tiene huella. Un error solo de `descarga` con la huella igual significa que lo guardado ya está al día, así que resolverlo es lo correcto.
- Así no hace falta un parámetro nuevo ni distinguir por `tipe`.

**Alternativa descartada:** aplicar el atajo solo en `updateInfo`. Dejaría a las otras tareas rehaciendo scoring y V9 sin necesidad, y añadiría un parámetro más.

**Resultado:** no se crea un valor nuevo como `sin_cambios`. Los que llaman a `procesar_lote` (`updateInfo` y `reprocesarErrores`) ya tratan `ok` como éxito.

### D4. `revisada_at` por `codigo_bdns`, para todo lo que se pidió a BDNS
**Qué:** una sola sentencia al final del lote, que de paso escribe la huella de D2:

```sql
UPDATE convocatorias c
SET revisada_at = NOW(), bdns_hash = COALESCE(v.hash, c.bdns_hash)
FROM (VALUES %s) AS v (codigo, hash)
WHERE c.codigo_bdns = v.codigo
```

- Para las completas `v.hash` es su huella; para las sin cambios es la que ya tenían; para el resto es NULL.
- Se hace por `codigo_bdns` porque `no_existe`, `no_canonica` y los errores de descarga no tienen `dat['id']`.
- Las convocatorias nuevas todavía no tienen fila antes del UPSERT, pero el UPDATE va después, así que también quedan anotadas.

**Si esta sentencia falla:** se registra con etapa `cierre`, sin convocatoria, y no cambian los resultados. La consecuencia es benigna: sin huella, la siguiente vez se procesan por completo.

**Por qué `revisada_at` también con `error`:** la cadencia es cosa de la revisión y los reintentos de `reprocesarErrores`. Así una convocatoria que falla siempre no se queda en cabeza ocupando el tope cada día.

**Sentencias:** son dos más por lote (el SELECT de D3 y este UPDATE), más las dos de anuncios. Siguen sin depender del tamaño del lote.

### D5. UPSERT completo
**Qué:**
- Se añaden al `DO UPDATE SET`: `numero_convocatoria`, `descripcion_leng`, `sede_electronica`, `fecha_recepcion`, `bases_reguladoras`, `url_bases_reguladoras`, `publica_diario_oficial`, `ayuda_estado`, `finalidad_id` y `reglamento_id`.
- Se añade `bdns_hash = NULL` (D2).
- `id`, `fuente`, `procesada` y `created_at` no se tocan.

**Detalle:** el detalle de BDNS no trae `numeroConvocatoria`, así que la columna quedará NULL al volver a guardar. Se acepta: es lo que da BDNS y hoy ya entra NULL en las convocatorias nuevas.

### D6. Tabla `anuncios`

```sql
CREATE TABLE anuncios (
    convocatoria_id   BIGINT NOT NULL REFERENCES convocatorias(id) ON DELETE CASCADE,
    num_anuncio       BIGINT NOT NULL,
    titulo            TEXT,
    titulo_leng       TEXT,
    texto_html        TEXT,
    texto             TEXT,
    texto_leng        TEXT,
    url               TEXT,
    cve               TEXT,
    diario_oficial    TEXT,
    fecha_publicacion DATE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (convocatoria_id, num_anuncio)
);
CREATE INDEX idx_anuncios_fts ON anuncios USING gin (
    to_tsvector('spanish', COALESCE(titulo, '') || ' ' || COALESCE(texto, '')));
```

**Clave `(convocatoria_id, num_anuncio)`, no `num_anuncio` solo.** No está comprobado que `numAnuncio` sea único en todo BDNS: un mismo extracto podría servir a varias convocatorias. La clave compuesta funciona en los dos casos.

**Guardado:** fase nueva `_guardar_anuncios` después de documentos, con `_fase('anuncio', guardadas, ...)`. Son dos sentencias por lote, con el patrón de los documentos:
- DELETE de los que no están en la lista nueva: `USING (VALUES %s) AS v(convocatoria_id, nums)` con `num_anuncio <> ALL(v.nums)`;
- `INSERT … ON CONFLICT (convocatoria_id, num_anuncio) DO UPDATE SET … , updated_at = NOW() WHERE (anuncios.titulo, …) IS DISTINCT FROM (EXCLUDED.titulo, …)`. Así `updated_at` solo se mueve si algo cambió.

**Si fallan los anuncios:**
- El scoring y el embedding siguen, porque se calculan sobre `guardadas`, no sobre las que pasaron los anuncios.
- Las completas pasan a ser `puntuadas ∩ embebidas ∩ con_anuncios`.

**HTML a texto plano:**
- Una subclase de `html.parser.HTMLParser` (biblioteca estándar) que mete un salto de línea en `p`, `br`, `li`, `div` y `tr`, junta los espacios y decodifica las entidades.
- No se usa bs4: no está en `requirements.txt` y la spec del robot pide mantenerlo ligero.
- `texto_leng` se guarda en texto plano.

### D7. Selección de la revisión en SQL
**Qué:** `datBBDD.select_convocatorias_a_revisar(db, limite)`, una consulta:

```sql
WITH g AS (
  SELECT id, codigo_bdns, estado_vigencia, revisada_at,
         CASE WHEN estado_vigencia IN ('Abierta','Pendiente') THEN 1
              WHEN estado_vigencia IN ('Indefinida','SinDatos')
                OR (estado_vigencia = 'Cerrada'
                    AND fecha_fin_origen IN ('calculada','texto')
                    AND fecha_fin_solicitud >= CURRENT_DATE - 90) THEN 2
              ELSE 3 END AS grupo
  FROM convocatorias)
SELECT * FROM g
WHERE revisada_at IS NULL
   OR (grupo = 1 AND revisada_at::date <  CURRENT_DATE)
   OR (grupo = 2 AND revisada_at::date <= CURRENT_DATE - 7)
   OR (grupo = 3 AND revisada_at::date <= CURRENT_DATE - 30)
ORDER BY grupo, revisada_at NULLS FIRST, id DESC
LIMIT %s
```

**Por qué el origen del fin en el grupo 2:**
- Una cerrada con el fin dado por BDNS ya la dio por terminada BDNS: es raro que cambie, y basta con revisarla cada mes.
- Una cerrada con el fin calculado o sacado del texto la cerró el robot con su estimación. Si BDNS publica después la fecha real, puede volver a abrirse: esas se revisan cada semana.
- La ventana de 90 días se mantiene. Sin ella, el grupo 2 tendría 3.932 convocatorias (unas 562 al día) en lugar de 2.098 (unas 300).
- Con los datos del 2026-11-24, la demanda en régimen normal es de unas 1.470 revisiones al día: 994 + 2.098/7 + 5.264/30.

**Comparación por días, no por horas.** Así una ejecución diaria a las 06:00 que una vez termine más tarde no deja fuera las del día siguiente.

**Sin índice en `revisada_at`.** Son unas 8.400 filas: una lectura secuencial es inmediata.

**`--dry-run`:** reutiliza la consulta para el recuento por grupo y la lista. Usa la conexión normal, con solo SELECT.

### D8. `updateInfo.py`
**Opciones:**
- `argparse` con `--limite` (2.000 por defecto, por encima de la demanda diaria de D7), `--codigo` y `--dry-run`.
- `--codigo` se salta la cadencia.

**Proceso:**
- `procesar_convocatorias(codigos, db, 'UPDATE', ejecucion, pausa=0.5)`.
- Se mantiene el cierre por `no_existe` y `no_canonica`.

**Salida:** imprime el recuento por grupo y por resultado, además de `ejecucion.resumen()`.

**Código de salida:** 0 salvo una excepción no controlada. Los errores por convocatoria no paran el `.bat`, igual que en las demás tareas.

### D9. Etapa `anuncio`
**Código:** `ETAPAS_REPROCESABLES` pasa a incluir `anuncio`. `reprocesarErrores.py` y `cerrar_pendientes` lo heredan sin más cambios.

**Imagen docker:** `registro_errores.py` va en ella, pero la ingesta no usa esa lista para nada que cambie. Basta con reconstruir la imagen cuando convenga; no es obligatorio.

### D10. `ejecutar_ingesta.bat`
**Pasos:** pasan a ser 9. El 3 es `updateInfo.py --limite %LIMITE_REVISION%`, y de `updateConvoca` en adelante se corren un número: `convRecientes`, `reprocesarErrores`, `updateInfo`, `updateConvoca`, `resolverHistorial`, docker, `clasificarBloques`, `resumirConvocatorias` y estandarización.

**Orden y por qué:**
- La revisión va después de `reprocesarErrores`. El reproceso anota `revisada_at` en lo que pide a BDNS, así que la revisión no vuelve a pedir ese mismo día las convocatorias reprocesadas. En el orden contrario, una convocatoria que fallara en la revisión se volvería a pedir unos minutos después en el reproceso.
- La revisión va antes que `updateConvoca`, para que este recalcule el estado por calendario de las que no cambiaron.
- También va antes que `resolverHistorial`, para que las V9 pendientes que crea la revisión se resuelvan ese mismo día.

### D11. Resumen al día con los datos clave
**Qué:**
- Columna `convocatorias.resumen_huella TEXT`.
- Una sola expresión SQL en `keywords/resumen.py` (`SQL_HUELLA`), usada para leer y para comparar:

  ```sql
  md5(concat_ws('|', COALESCE(presupuesto_total::text, ''), COALESCE(descripcion, ''),
                COALESCE(fecha_inicio_solicitud::text, ''), COALESCE(fecha_fin_solicitud::text, ''),
                COALESCE(text_inicio, ''), COALESCE(text_fin, ''),
                COALESCE(beneficiarios_ids::text, '')))
  ```
- La consulta que lee la entrada de cada convocatoria devuelve también esa huella, y el UPDATE guarda la huella leída, no la recalcula. Así la huella corresponde siempre a los datos que vio el modelo.

**Pasadas de `resumirConvocatorias.py`**, en este orden:
1. **Siembra:** una sentencia `UPDATE … SET resumen_huella = <SQL_HUELLA> WHERE titulo IS NOT NULL AND resumen_huella IS NULL`. Solo afecta a las resumidas antes de la 017, porque después todo resumen se guarda con huella. No llama al modelo. No se hace con `--ensayo`.
2. **Cambios:** resumidas con `resumen_huella IS DISTINCT FROM <SQL_HUELLA>`, la misma espera a los documentos y menos de 3 errores `resumen` pendientes. Se rehacen título, resumen, objetivo y sus fuentes en una llamada, con la versión actual del prompt.
3. **Objetivo** (la de antes, ampliada con D12).
4. **Nuevas** (la de antes).

`--limite` cuenta las tres pasadas que llaman al modelo.

**Por qué en la tarea del resumen y no en la ingesta:**
- La ingesta no sabe qué datos usa el resumen. Si el UPSERT vaciara el título al cambiar un campo, el dashboard se quedaría sin título hasta el día siguiente, y la lista de campos viviría en dos sitios.
- Así el UPSERT sigue sin tocar `titulo`, `resumen` ni `objetivo` (trampa de CLAUDE.md).

**Por qué la siembra en código y no en la migración:** la expresión vive solo en `resumen.py`. Copiarla en la 017 abriría la puerta a dos huellas distintas para los mismos datos.

**Errores:**
- Se resuelven cuando la convocatoria tiene título y su huella está al día.
- Si se resolvieran solo por tener título, un fallo al rehacer una convocatoria ya resumida se cerraría en la misma ejecución y nunca llegaría al tope de 3.

**Alternativa descartada:** comparar con la huella de BDNS (`bdns_hash`, D1). Cambia con cualquier campo, anuncio o documento, y rehacer el resumen cuesta dinero en cada llamada.

### D12. Fuentes del objetivo en una tabla con claves foráneas
PostgreSQL no admite claves foráneas sobre los elementos de un array, así que la columna se sustituye por una tabla:

```sql
CREATE TABLE objetivo_fuentes (
    convocatoria_id BIGINT   NOT NULL REFERENCES convocatorias(id)    ON DELETE CASCADE,
    chunk_id        BIGINT   NOT NULL REFERENCES documento_chunks(id) ON DELETE CASCADE,
    orden           SMALLINT NOT NULL,   -- orden de la cita
    PRIMARY KEY (convocatoria_id, chunk_id)
);
CREATE INDEX idx_objetivo_fuentes_chunk ON objetivo_fuentes (chunk_id);
```

**Índice por `chunk_id`:** sin él, cada borrado de fragmentos en cascada recorre la tabla entera.

**Migración 017:**
- copia las citas actuales (`unnest(objetivo_fuentes) WITH ORDINALITY`), solo las de fragmentos que existen;
- comprueba en el `DO $$` que el número de filas coincide con el de citas válidas;
- quita la columna;
- rehace `chk_conv_objetivo` sin las dos condiciones sobre las fuentes. Un CHECK no puede mirar otra tabla.

**Escritura:** el UPDATE del objetivo, el DELETE de las fuentes anteriores y el INSERT de las nuevas van en una transacción por lote (`db.conectar_transaccional()`). Así nunca queda un objetivo `bases` con las fuentes a medias. Los errores siguen yendo por la conexión en autocommit.

**Objetivo sin citas:** la pasada del objetivo añade a sus candidatas las de origen `bases` sin ninguna fila en `objetivo_fuentes`. El resultado puede ser `bases` con otras citas o `bdns`; la regla «no sustituir un `bdns` por otro `bdns`» no aplica, porque el anterior era `bases`. Si le quedan citas, se mantiene: la finalidad sigue respaldada por ellas.

**`--ensayo`:** el CSV sigue igual, con las fuentes en una columna.

## Risks / Trade-offs

- **Primera vuelta: unas 8.356 convocatorias por el camino completo**, porque todas empiezan con la huella vacía. Cada una genera una versión de scoring, una V9 pendiente y un embedding en CPU.
  → La reparten el tope y la cadencia: ~1.000 diarias del grupo 1 más el resto del tope.
  → `resolverHistorial` usa `historial_cache`.
  → Antes de fijar `LIMITE_REVISION`, ensayo con `--limite 50` para medir el tiempo por convocatoria.
- **Huella sensible a cambios sin importancia**, por ejemplo que BDNS reordene una lista.
  → Solo cuesta procesar de más.
  → Comprobado estable entre peticiones seguidas. Si en la práctica sale inestable, normalizar el orden de las listas antes de calcularla.
- **Nivel bajo un rato:** mientras V9 está pendiente (V9=1) el nivel de una convocatoria revisada puede bajar.
  → `resolverHistorial` corre después en el mismo `.bat`.
- **Cambio de configuración de scoring:** ya no se vuelve a puntuar al revisar.
  → Nunca hubo un repuntuado programado. Para forzarlo: `UPDATE convocatorias SET bdns_hash = NULL WHERE …`, documentado en CLAUDE.md.
- **Peticiones a BDNS:** hasta 2.000 diarias con 0,5 s de pausa (unas 1.470 en régimen normal).
  → Es el mismo ritmo que el reproceso. Si BDNS empieza a responder 429 o 5xx en masa, bajar `LIMITE_REVISION`.
- **`numero_convocatoria`:** pasa a NULL en las existentes al revisarlas, porque BDNS no lo da en el detalle.
  → Se acepta, ver D5.
- **Coste del resumen:** cada convocatoria resumida que cambie en sus datos clave cuesta una llamada (~0,0012 $).
  → Lo acota `LIMITE_RESUMEN`. En la primera vuelta de la revisión cambiarán sobre todo las fechas que BDNS haya corregido.
- **Siembra con datos ya cambiados:** si una convocatoria cambió entre su resumen y la 017, la siembra le pone la huella de los datos nuevos y no se rehace.
  → Se acepta: son las 238 del arranque, y la alternativa (rehacerlas todas) cuesta unos 0,30 $ y no se pidió.
- **Orden de `beneficiarios_ids`:** si la ingesta guardara el mismo conjunto en otro orden, la huella cambiaría.
  → Solo cuesta una llamada de más. Si pasa, ordenar el array en `SQL_HUELLA`.

## Migration Plan

1. `pg_dump -U postgres oceano_azul > backup_pre_017.sql`.
2. **Migración 017**, re-ejecutable. Contiene:
   - `ALTER TABLE convocatorias ADD COLUMN IF NOT EXISTS bdns_hash TEXT, ADD COLUMN IF NOT EXISTS revisada_at TIMESTAMPTZ`;
   - `CREATE TABLE IF NOT EXISTS anuncios` y su índice;
   - CHECK de `etapa` con `anuncio`, además de las que ya tiene tras la 016 (`bloque`, `resumen` y `objetivo` incluidas);
   - `ADD COLUMN IF NOT EXISTS resumen_huella TEXT`;
   - la tabla `objetivo_fuentes` con su índice, la copia de las citas, `DROP COLUMN objetivo_fuentes` y `chk_conv_objetivo` nuevo (D12);
   - un `DO $$` de verificación.

   Va a la vez que el código nuevo, sin que corra el `.bat` entre medias: sin las columnas el UPSERT nuevo falla, y sin `objetivo_fuentes` el `resumirConvocatorias.py` anterior falla.
3. Desplegar el código y lanzar `python updateInfo.py --dry-run`.
4. Ensayo con `python updateInfo.py --limite 50`, con el visto bueno del usuario. Comprobar:
   - que hay anuncios guardados;
   - que hay huellas;
   - que una segunda ejecución con `--codigo` de una de ellas da «sin cambios».
5. Fijar `LIMITE_REVISION` en el `.bat`.
6. Primera ejecución de `resumirConvocatorias.py` con el visto bueno del usuario: la siembra da huella a las resumidas y la pasada de cambios no envía ninguna al modelo, salvo las que cambió la revisión.

**Vuelta atrás:**
- Revertir el código.
- En la base, solo si hace falta:
  - `DROP TABLE anuncios`;
  - `ALTER TABLE convocatorias DROP COLUMN bdns_hash, DROP COLUMN revisada_at, DROP COLUMN resumen_huella`;
  - `ADD COLUMN objetivo_fuentes BIGINT[]`, rellenarla desde `objetivo_fuentes` (`array_agg(chunk_id ORDER BY orden)`), restaurar `chk_conv_objetivo` de la 016 y `DROP TABLE objetivo_fuentes`;
  - restaurar el CHECK de etapa de la 016, solo si no hay filas con etapa `anuncio`.
- El código anterior ignora `bdns_hash`, `revisada_at`, `resumen_huella` y `anuncios`, pero no funciona sin la columna `objetivo_fuentes`. Si se revierte el código, hay que deshacer también la parte de D12.

## Open Questions

- Valor definitivo de `LIMITE_REVISION`: se decide con el ensayo del paso 4, partiendo de 2.000 y de una demanda de unas 1.470 al día. No cambia el diseño.
