# Proposal

## Why

Cuando BDNS no da `fechaFinSolicitud`, el fin de plazo se estima con el texto libre `textFin` (`keywords/resolucion_fechas.py`), y el analizador falla en los plazos más comunes. Medido en la base el 2026-11-12: de 8.151 convocatorias, **2.161 tienen un plazo con duración en `text_fin`** («15 días hábiles…», «Quince (15) días…», «20 dies hàbils…») **y se guardaron mal**:

- **1.237 con fin = recepción + 1**: el texto no encaja en el patrón de duración y cae en la regla «día siguiente». Se marcan `Cerrada` al día siguiente de llegar; 513 se recibieron desde agosto. Al estar cerradas, no se descargan sus documentos ni se estandarizan, y el resumen nuevo diría que están cerradas.
- **924 con fin NULL**: no se reconoce el plazo y quedan en `SinDatos` (o en `Indefinida`); 363 son de desde agosto.

Pasa con dígitos y con letra:
- El patrón de duración no admite «desde **el** día siguiente».
- Exige que el texto nombre la publicación.
- Solo entiende «días» en castellano (no «dies» ni «dias» en gallego).
- No conoce los números en letra a partir de «doce» («quince», «veinte», «treinta», «deu», «quinze», «vint», «dez», «vinte»).

Hay que arreglarlo antes de dar por bueno el resumen (tarea 3.4 de `resumen-titulo-convocatorias`): el resumen se escribe una sola vez y con estas fechas se quedaría mal para siempre.

## What Changes

**Analizador de plazos (`keywords/resolucion_fechas.py`).**
- **Duraciones:**
  - **Formas:** en cifras, en letra y la mixta «Quince (15) días».
  - **Lenguas:** castellano, catalán y gallego.
  - **Unidades:** días (hábiles o naturales), meses y años.
- **Ordinales:** «décimo día hábil», «15º día», «vigésimo», «desè dia hàbil».
- **Referencias del plazo:**
  - **Publicación**, con o sin «día siguiente», «desde el siguiente», «tras» o «posteriores a». El fin se cuenta desde la recepción, como hoy.
  - **Inicio:** desde la fecha de inicio.
  - **Sin referencia** («15 días hábiles», «Un mes»): desde la fecha de inicio, o desde la recepción si no la hay.
  - **Otro hecho** (notificación, finalización de una actividad…): no se estima, como hoy.
- **Regla «día siguiente»:** si el texto da una duración, ya no sirve como fecha de fin. Solo queda para los textos que no la dan.
- **Fechas explícitas:**
  - el formato `AAAA-MM-DD`;
  - los meses en gallego que faltan («outubro», «setembro», «decembro», «maio»…) y «setiembre».
  - Una fecha explícita se usa aunque el texto diga «o hasta agotar el presupuesto» (hoy la descarta el filtro de hechos: 28 convocatorias sin fin).
  - Una fecha imposible («31 de septiembre», «18/0/2026») sigue sin estimarse.
- **Tests:** archivo nuevo `tests/test_resolucion_fechas.py` con los textos reales de la base, uno por forma.

**Origen de cada fecha (migración 014).** Casi todas las fechas que se arreglan aquí son un cálculo (duración contada desde la recepción, hábiles × 1,4), no un dato de BDNS. El usuario final las tiene en cuenta, así que tiene que poder distinguirlas:
- dos columnas nuevas en `convocatorias`, `fecha_inicio_origen` y `fecha_fin_origen`: `bdns` (campo estructurado de BDNS), `texto` (fecha escrita tal cual en el texto) o `calculada` (duración, ordinal o «día siguiente»); NULL si no hay fecha;
- la fecha de BDNS manda siempre: solo se calcula la que BDNS deja vacía (inicio, fin o las dos);
- `resolver_fechas()` devuelve el origen de cada fecha y la carga lo guarda;
- para las ya guardadas, el origen se deduce sin pedir nada a BDNS (ver design.md, D6) y se comprueba con una muestra contra BDNS.

**Recálculo de lo ya guardado (`scripts/recalcular_plazos.py`, tarea de una vez).**
- **Candidatas:** las convocatorias con `text_fin` y fin NULL (BDNS no lo daba), y las que tienen fin = recepción + 1 con una duración en el texto. Son las dos huellas del fallo.
- **Cálculo:** con las fechas y los textos ya guardados, sin pedir nada a BDNS. Se rehacen el fin, el inicio solo si estaba NULL, y el estado.
- **`--ensayo CSV`:** sesión de solo lectura que deja el antes y el después de cada convocatoria, para revisarlo antes de escribir.
- **Escritura:** se aplica en una transacción por lote. Antes, `pg_dump` y aprobación del usuario.
- **Lo que no toca:** el scoring, el embedding y los documentos (no dependen de las fechas).

## Capabilities

### New Capabilities
- `resolucion-fechas-plazo`: cómo se estiman la fecha de inicio, la fecha de fin y el estado de vigencia de una convocatoria cuando BDNS solo da el plazo en texto libre, y cómo se corrigen las fechas ya guardadas cuando cambia el analizador.

### Modified Capabilities
_Ninguna._ Ninguna spec actual describe el análisis de fechas: `insercion-por-lotes` solo dice que las fechas se preparan en la fase 2.

## Impact

- **Código:**
  - `keywords/resolucion_fechas.py`, su único dueño. `datBBDD._fila_upsert` y `updateConvoca.estado_actual` siguen llamando a `resolver_fechas()` con la misma firma y el mismo resultado.
  - `scripts/recalcular_plazos.py` (nuevo).
  - `tests/test_resolucion_fechas.py` (nuevo).
- **Base de datos:**
  - Migración `014_convocatorias_origen_fechas.sql`: `fecha_inicio_origen` y `fecha_fin_origen` en `convocatorias` (la 013 es del resumen, en su rama). `schema_init.sql` se actualiza.
  - El recálculo actualiza `fecha_fin_solicitud`, `fecha_inicio_solicitud` y `estado_vigencia` de unas 2.230 convocatorias, y el origen de las fechas de todas.
  - `datBBDD` guarda el origen en el UPSERT.
- **Fuera de este repositorio:** el panel tiene que mostrar las fechas `calculada` como aproximadas, y la ficha estandarizada (`keywords/estandarizacion.py`) aún no recibe el origen.
- **Efecto en el resto del proceso:**
  - **Más trabajo durante unos días:** las que vuelvan a `Abierta` entran en la ingesta de documentos (docker), en la clasificación por bloques y en la estandarización de las siguientes ejecuciones. Los topes de cada paso (`LIMITE_*` en `ejecutar_ingesta.bat`) reparten esa carga.
  - **Resumen:** `resumirConvocatorias.py` aún no está en producción; con este cambio aplicado antes, las convocatorias nuevas se resumen con su estado bueno.
- **Fuera de alcance:**
  - un calendario real de días hábiles (se sigue aproximando hábiles × 1,4);
  - los plazos en euskera.
