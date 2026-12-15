# Proposal

## Why

BDNS corrige y completa las convocatorias después de publicarlas: fechas de plazo que llegan más tarde, bases reguladoras, extractos publicados en el BOE (anuncios). Hoy la base de datos no se entera:
- `updateInfo.py` no está en `ejecutar_ingesta.bat`;
- solo mira las Abiertas, Pendientes e Indefinidas, nunca las 256 `SinDatos` (las que esperan sus fechas; eran 1.181 antes del recálculo de plazos) ni las cerradas;
- cuando refresca, rehace scoring, V9 y embedding aunque BDNS no haya cambiado nada;
- el UPSERT deja sin actualizar 10 campos;
- los anuncios no se guardan;
- el título, el resumen y el objetivo se generan una sola vez: si BDNS cambia después el presupuesto, el plazo o los beneficiarios, se quedan desfasados;
- `objetivo_fuentes` es un array sin clave foránea: si se borra un documento, el objetivo sigue citando fragmentos que ya no existen.

## What Changes

**Tarea de revisión.**
- `updateInfo.py` pasa a ser la tarea diaria de revisión de las convocatorias existentes contra BDNS.
- **Cadencia por estado**:
  - Abierta y Pendiente: diaria;
  - Indefinida, SinDatos y Cerrada con fin de plazo en los últimos 90 días calculado por el robot o sacado del texto (`fecha_fin_origen` `calculada` o `texto`): semanal. Son las cerradas que pueden volver a abrirse si BDNS publica después la fecha real;
  - el resto de Cerradas (fin dado por BDNS, o anterior a esos 90 días): mensual.
- Prioridad para las que llevan más tiempo sin revisar.
- **Opciones**: tope por ejecución (`--limite`, 2.000 por defecto), `--codigo` y `--dry-run`, con pausa de 0,5 s entre peticiones.
- Entra en `ejecutar_ingesta.bat` como paso 3 de 9, después de `convRecientes` y `reprocesarErrores`.

**Huella del JSON de BDNS.**
- **Columnas nuevas**: `convocatorias.bdns_hash` (sha256 del detalle sin `advertencia`) y `convocatorias.revisada_at`.
- **Si la huella no cambia**, solo se anota la revisión: no se rehacen el UPSERT, los documentos, los anuncios, el scoring ni el embedding.
- **Si cambia**, la convocatoria sigue el camino completo.
- Vale para todas las tareas de carga, no solo para la revisión.

**UPSERT completo.** También se actualizan estos campos:
- `numero_convocatoria`, `descripcion_leng`, `sede_electronica`, `fecha_recepcion`;
- `bases_reguladoras`, `url_bases_reguladoras`;
- `publica_diario_oficial`, `ayuda_estado`;
- `finalidad_id`, `reglamento_id`.

Las fechas de plazo y el estado ya se actualizaban.

**Anuncios.**
- **Tabla nueva** `anuncios`, con una fila por anuncio de BDNS: título, texto en HTML y en texto plano, url, CVE, diario oficial y fecha de publicación.
- **Fase nueva en la carga**, después de los documentos: se borran los que BDNS ya no lista y se insertan o actualizan los demás.
- **Por ahora solo se guardan**; no alimentan la estandarización ni los fragmentos.

**Resumen al día con los datos clave.**
- **Columna nueva** `convocatorias.resumen_huella`: huella del presupuesto, la descripción (título oficial), las fechas y textos del plazo y los beneficiarios con los que se generó el resumen.
- **Pasada nueva** en `resumirConvocatorias.py`, antes de las demás: rehace el título, el resumen y el objetivo de las convocatorias resumidas cuyos datos clave han cambiado. El estado de vigencia no cuenta.
- Si falla, se conserva lo anterior y se registra un error `resumen`.
- Las ya resumidas reciben su huella en la primera ejecución, sin llamar al modelo.
- El UPSERT de la ingesta sigue sin tocar estas columnas.

**Fuentes del objetivo con clave foránea.**
- **Tabla nueva** `objetivo_fuentes` (convocatoria, fragmento citado y orden), con claves foráneas a `convocatorias` y `documento_chunks` y `ON DELETE CASCADE`. Sustituye a la columna `convocatorias.objetivo_fuentes`.
- La migración copia las citas actuales (174 convocatorias y 250 citas el 2026-11-24, ninguna rota) y quita la columna.
- Un objetivo de origen `bases` que se queda sin citas, porque se borraron sus fragmentos, se rehace en la pasada del objetivo.

**Errores.**
- Etapa nueva `anuncio` en `errores_procesamiento`.
- Es reprocesable, igual que `scoring` y `embedding`.

**Migración.** Migración 017 y actualización de `schema_init.sql`. Antes de aplicarla, `pg_dump`.

## Capabilities

### New Capabilities
- `revision-convocatorias-bdns`: tarea de revisión periódica de las convocatorias guardadas contra BDNS, con su selección, su cadencia por estado, su tope y su anotación de la revisión.
- `anuncios-convocatorias`: guardado de los anuncios de cada convocatoria que publica BDNS (extractos en diarios oficiales).

### Modified Capabilities
- `insercion-por-lotes`:
  - se añade el atajo de «sin cambios» por huella;
  - el UPSERT guarda todos los campos de BDNS;
  - la fase de anuncios se aísla como las demás.
- `registro-errores-procesamiento`:
  - etapa `anuncio` en el registro, la resolución y el reproceso de errores;
  - la lista de etapas conserva `bloque`, `resumen` y `objetivo` (migraciones 012, 013 y 016), que ya existen;
  - los errores `resumen` se resuelven solo cuando el resumen está al día con los datos clave.
- `resumen-convocatorias`:
  - el título, el resumen y el objetivo se rehacen cuando cambian los datos clave;
  - las fuentes del objetivo se guardan con referencia a cada fragmento citado;
  - un objetivo `bases` sin citas se rehace.

## Impact

**Código.**
- `updateInfo.py`, que se reescribe.
- `keywords/datBBDD.py`:
  - UPSERT, huella y fase de anuncios;
  - consulta de selección de la revisión.
- `keywords/registro_errores.py`: etapa `anuncio` entre las reprocesables.
- `reprocesarErrores.py`: selecciona también los errores de etapa `anuncio`.
- `ejecutar_ingesta.bat`: paso nuevo y renumeración.
- `resumirConvocatorias.py` y `keywords/resumen.py`: huella de los datos clave, pasada de cambios y tabla `objetivo_fuentes`.
- Tests: `tests/test_update_info.py`, `tests/test_datbbdd_lotes.py`, `tests/test_registro_errores.py` y `tests/test_resumir_convocatorias.py`.
- `CLAUDE.md`.

**Esquema.** `migrations/017_revision_bdns_anuncios.sql` y `schema_init.sql`:
- tabla `anuncios`;
- tres columnas nuevas en `convocatorias` (`bdns_hash`, `revisada_at`, `resumen_huella`);
- tabla `objetivo_fuentes`, que sustituye a la columna `convocatorias.objetivo_fuentes`, y `chk_conv_objetivo` sin la parte de las fuentes;
- CHECK de `etapa`.

**Carga.**
- **Primera vuelta:** todas las convocatorias tienen la huella vacía, así que siguen el camino completo. Eso crea una versión nueva de scoring, deja V9 pendiente y recalcula el embedding de unas 8.356 convocatorias (a 2026-11-24), repartidas por la cadencia y el tope. `resolverHistorial.py` recibe esa carga, pero la amortigua `historial_cache`.
- **Después:** solo se procesa de verdad lo que BDNS cambió.
- **Peticiones a BDNS:** unas 1.470 al día en régimen normal (con los datos del 2026-11-24: 994 del grupo diario, unas 300 del semanal y unas 175 del mensual), con 0,5 s de pausa entre ellas.

**Coste del LLM.** Una llamada a OpenRouter (~0,0012 $) por cada convocatoria resumida cuyos datos clave cambien, dentro del mismo `--limite` del resumen.

**Dependencias.** Ninguna nueva. El HTML se pasa a texto plano con la biblioteca estándar.
