# Design

## Context

- **Datos de BDNS que ya tenemos** (ver proposal.md, Why, para las cifras):
  - `convocatorias.url_bases_reguladoras` y `convocatorias.bases_reguladoras` (texto con la cita);
  - la tabla `anuncios`, con 199 extractos del BOE (`BOE-B-…`), que BDNS reenvía con su texto.

  Ninguna de las dos fuentes trae el contenido de las bases.
- **API de datos abiertos del BOE**, comprobada en vivo el 2026-12-14:
  - Sumario: `GET https://www.boe.es/datosabiertos/api/boe/sumario/AAAAMMDD` (con `Accept: application/json`). Trae las secciones y, de cada documento, `identificador`, `titulo`, `url_xml`, `url_html` y `url_pdf`. No trae materias ni departamento. Un día sin BOE devuelve 404 («La información solicitada no existe»). Hay sumarios al menos desde 2009.
  - Documento: `GET https://www.boe.es/diario_boe/xml.php?id=BOE-A-…`. Raíz `<documento>` con:
    - `<metadatos>`: identificador, departamento, rango, `numero_oficial`, `fecha_disposicion`, `fecha_publicacion`, `seccion`, `subseccion`, `url_eli`, `url_pdf`, `estatus_derogacion`, `vigencia_agotada`…;
    - `<analisis>`: `<materias>` con código (Ayudas 420, Subvenciones 6800…); en los anuncios, `<tipo codigo="63">Subvenciones (SNPS)</tipo>`; `<referencias><anteriores|posteriores>`, cada una con `referencia`, `<palabra>` y `<texto>`;
    - `<texto>`: párrafos `<p class="articulo|parrafo|…">`.

    Si el identificador no existe, responde **HTTP 200** con `<error><descripcion>Documento con referencia desconocida.</descripcion></error>`.
  - ELI: `https://www.boe.es/eli/es/<rango>/<AAAA>/<MM>/<DD>/<numero>/dof/spa/xml` devuelve el mismo XML de documento. Un ELI que no existe responde **HTTP 200 con una página HTML**.
  - Comprobado:
    - «Orden CUD/508/2021, de 25 de mayo» → `/eli/es/o/2021/05/25/cud508` → `BOE-A-2021-8863`;
    - «Real Decreto 609/2026, de 22 de julio» → `/eli/es/rd/2026/07/22/609` → `BOE-A-2026-16010`;
    - una cita autonómica (Orden AGM/5/2024) no resuelve.
  - Los extractos empiezan por `BDNS(Identif.):945465`.
  - Los reales decretos de ayudas pueden ir en la sección I (el RD 609/2026 lleva las materias Ayudas y Subvenciones).
- **Patrones del robot que se siguen:**
  - `resumirConvocatorias.py` y `clasificarBloques.py`: `[AVISO]` y código 0 si el servicio no responde, tope de 3 errores pendientes, `--ensayo CSV` en sesión de solo lectura, `--limite`;
  - `keywords/db.py`: `conectar_transaccional()` para escribir por unidades y `conectar()` (autocommit) para `Ejecucion`;
  - `keywords/registro_errores.Ejecucion` es el único escritor de errores;
  - migraciones numeradas con `DO $$` de verificación, y `schema_init.sql` al día.

## Goals / Non-Goals

**Goals:**
- Un único modelo de datos de documentos del BOE, válido para estas dos vías y para las que vengan, de modo que añadir más secciones o más materias no cambie el esquema.
- Uniones con convocatorias solo por claves seguras, todas explicables por su vía.
- Reanudable y barato: si se corta, se sigue donde se quedó, y no se repiten peticiones sin motivo.

**Non-Goals:**
- Interpretar el texto (extraer importes, plazos, beneficiarios): lo harán después los bloques, el resumen y la estandarización.
- Mantener una copia del XML original: se vuelve a pedir si hace falta reprocesar.
- Paralelizar las peticiones al BOE: el volumen no lo necesita y una petición tras otra es más amable con el servicio.

## Decisions

### 1. Dos tareas y un módulo compartido
- `keywords/boe.py` contiene todo lo que no depende de la vía:
  - el cliente HTTP (sumario, documento por identificador y por ELI, reintentos y pausa);
  - la lectura del XML a una estructura de documento;
  - la detección de «no encontrado»;
  - las expresiones de identificador, ELI y cita, y la cita convertida en ELI;
  - el filtro de relevancia;
  - el guardado de un documento con sus referencias.
- `boeBases.py` (vía A) y `boeSumario.py` (vía B) son tareas separadas: tienen entradas, cadencias y límites distintos, y cada una es un paso del proceso diario.
- **Alternativa descartada:** una sola tarea con subcomandos. No ahorra código, porque lo común ya está en el módulo, y mezclaría dos pasos que pueden fallar por separado.

### 2. Modelo de datos (migración `020_boe.sql`)
- **`boe_documentos`** (PK `identificador`): las columnas de los metadatos de la spec, más:
  - `materias JSONB` (`[{codigo, nombre}]`), `tipo TEXT` y `bdns_identif TEXT`;
  - `texto TEXT`: un párrafo por línea; los títulos de artículo quedan como líneas propias, para poder trocear por artículos más adelante;
  - `n_articulos INTEGER`, `huella TEXT` (sha256 del contenido leído), `descargado_at` y `revisado_at`.

  Índices por `bdns_identif` y `fecha_publicacion`.
- **`boe_referencias`**: (`identificador`, `sentido` `anterior|posterior`, `referencia`, `relacion`, `texto`). La PK es `(identificador, sentido, referencia, relacion)` y lleva un índice por `referencia`. Al guardar un documento se reemplazan sus filas. `referencia` no tiene FK, porque el documento referido puede no estar guardado.
  - **Alternativa descartada:** las referencias en JSONB dentro de `boe_documentos`. La pregunta «quién modifica a X» se haría con un JSONB inverso; una tabla con índice es más clara y más rápida.
- **`convocatoria_boe`**:
  - columnas `convocatoria_id` (FK, con `ON DELETE CASCADE`), `identificador` (FK a `boe_documentos`), `rol` y `via`, más `created_at`;
  - PK `(convocatoria_id, identificador, rol)`;
  - CHECK de `rol`: `bases`, `modificacion`, `convocatoria` o `extracto`;
  - CHECK de `via`: `enlace_id`, `enlace_eli`, `cita`, `bdns_identif` o `referencia`.
- **`boe_bases_busqueda`** (PK `convocatoria_id`, FK con cascade): `huella_entrada` (md5 del enlace y del texto de bases tal como estaban), `resultado` (`encontrada|no_encontrada|sin_via`), `via`, `identificador`, `buscada_at` y `revisada_at`. Evita volver a preguntar al BOE por convocatorias que no cambian.
- **`boe_sumarios`** (PK `fecha`): `con_boe BOOLEAN`, `n_revisados`, `n_guardados` y `leido_at`.
- **`errores_procesamiento`**: se añade `boe` al CHECK de etapa.
- **Por qué tablas aparte y no columnas en `convocatorias`:** el UPSERT de `datBBDD.py` no las toca y no puede pisarlas (la misma razón que en `objetivo_fuentes` y `anuncios`).

### 3. Búsqueda de las bases (vía A)
- Expresiones, aplicadas en este orden:
  - **identificador:** `BOE-A-(\d{4})-\s*(\d+)`, normalizado sin espacios;
  - **ELI:** `boe\.es/eli/es/[^?#\s]+`;
  - **cita:** `(Orden|Real Decreto(-ley)?)\s+(PREFIJO/)?N/AAAA, de D de MES`.
- Conversión de la cita en ELI:
  - rango: Orden → `o`, Real Decreto → `rd`, Real Decreto-ley → `rdl`;
  - número: prefijo en minúsculas pegado al número (`CUD/508` → `cud508`); sin prefijo, solo el número;
  - fecha con ceros a la izquierda.
- **Validación del documento encontrado por ELI** (para no unir un documento equivocado): el `numero_oficial` del XML debe coincidir con la cita y la fecha de la disposición con la fecha citada.
- **Orden modificadora:** el documento encontrado es modificador si alguna referencia anterior tiene una relación de modificación (`MODIFICA`, `SE MODIFICA`, `AÑADE`…; la lista exacta sale del ensayo) hacia un documento cuyas materias incluyen Ayudas o Subvenciones o cuyo título dice «bases reguladoras».
  - Se descarga ese documento y se repite el paso, hasta 3 niveles.
  - El último es `bases`; los intermedios, `modificacion`.
- **Posteriores:** de las bases se guardan y se unen como `modificacion` las referencias posteriores con relación de modificación, corrección, derogación o prórroga.
  - Las posteriores «de conformidad» (normas dictadas al amparo de estas bases, como las convocatorias) se guardan como referencias, pero no se descargan: quedan para el futuro.
- **Pasadas:**
  1. `nuevas`: sin búsqueda, o con una `huella_entrada` distinta de la actual;
  2. `revision`: `encontrada`, convocatoria no cerrada y `revisada_at` de hace más de 30 días. Vuelve a descargar las bases y sus posteriores.

  `--limite` cuenta las dos pasadas. `--codigo` fuerza una convocatoria.
- Una transacción por convocatoria: sus documentos, sus uniones y su búsqueda se guardan juntos.

### 4. Lectura del sumario (vía B)
- **Días:** desde el siguiente al máximo de `boe_sumarios.fecha` hasta hoy, con un tope de `MAX_DIAS` (30) y aviso. La primera vez, desde ayer. `--desde`/`--hasta` fuerzan el rango (para leer días anteriores).
- **Por cada documento** de las secciones `1`, `3` y `5B` del sumario se pide su XML, porque las materias y el tipo solo vienen ahí. Son unas 60-130 peticiones por día. Se guardan los relevantes y el resto se descarta sin guardar.
- **Relevancia:** constantes del módulo.
  - materias `420` (Ayudas) y `6800` (Subvenciones);
  - tipo `63` (Subvenciones SNPS).

  El ensayo lista, además, los descartados con «ayuda», «subvenc», «beca» o «bases reguladoras» en el título, para ver si el filtro se deja algo antes de darlo por bueno.
- **Transacción por día:** los documentos guardados del día y la anotación del día van juntos. Si se corta, ese día se vuelve a leer entero.
- **Errores:** un documento que falla se registra (etapa `boe`, `contexto.identificador`) y el día se da por leído. Al empezar, la tarea reintenta los identificadores con errores `boe` pendientes por debajo del tope.

### 5. Unión con convocatorias, en una sola consulta al final de cada tarea
Las dos tareas terminan con la misma unión, idempotente (`INSERT … ON CONFLICT DO NOTHING`):
- **`bdns_identif`:** `boe_documentos.bdns_identif = convocatorias.codigo_bdns`. Rol `extracto` en la sección V-B y `convocatoria` en el resto.
- **`referencia`:** un documento con una referencia anterior de modificación hacia unas bases unidas a una convocatoria pasa a estar unido a esa convocatoria como `modificacion`.

Así, un extracto guardado antes de que llegue su convocatoria se une solo cuando llega. La unión por la búsqueda de bases (`enlace_id`, `enlace_eli`, `cita`) se escribe en la transacción de cada convocatoria (decisión 3).

### 6. Cliente HTTP
- `requests` con sesión, User-Agent genérico (`oceano-azul-robot/1.0`, sin datos del usuario), pausa de 0,5 s entre peticiones y timeout de 30 s.
- Hasta 3 intentos con espera creciente ante errores de red, 429 y 5xx. Si se agotan, `ServicioNoDisponible`: la tarea guarda lo hecho, avisa y sale con 0.
- **«No encontrado»:** un 404 en el sumario (día sin BOE), una raíz `<error>` en `xml.php`, o una respuesta de ELI que no es XML con raíz `<documento>`.
- **Seguridad del XML:** se rechaza cualquier respuesta con `<!DOCTYPE` o `<!ENTITY` antes de leerla con `xml.etree` (el BOE no los usa). Evita las bombas de entidades sin añadir dependencias.

### 7. Ensayo
- `--ensayo CSV` abre `conectar_transaccional()` con `readonly=True` y no crea `Ejecucion`.
- Las bases dan una fila por convocatoria y el sumario una por documento revisado, con las columnas de la spec y la relación de modificación detectada.
- Deja el texto de los 20 primeros documentos en `output/boe/muestra/<identificador>.txt`.
- La base y `errores_procesamiento` no cambian.

### 8. Proceso diario
- `ejecutar_ingesta.bat` (rama `main-python`) pasa a 11 pasos: … `resolverHistorial`, **`boeSumario`**, **`boeBases`**, docker…
  - Van después de `updateInfo` y `updateConvoca`, para buscar con el enlace de bases ya revisado.
  - El sumario va antes que las bases, para que la unión por referencia vea los documentos de los dos.
  - Van antes de docker, porque no usan GPU.
- En `main` (Robocorp) se añaden los mismos pasos a `tareas.PASOS`, con sus tareas en `robot.yaml`, al fusionar.

## Risks / Trade-offs

- [El filtro por materias deja fuera documentos de ayudas] → el ensayo lista los descartados con títulos sospechosos; si salen, se amplían las constantes de relevancia antes de activar el paso.
- [La lista de relaciones de modificación del BOE (`<palabra>`) no está documentada] → el ensayo cuenta las relaciones que aparecen en las referencias, y la lista se fija con esos datos.
- [Un ELI construido acierta con un documento que no es el citado] → se valida el número oficial y la fecha antes de aceptarlo.
- [El BOE responde 200 en los errores] → «no encontrado» se decide por el contenido (decisión 6), con tests de los tres casos.
- [Cobertura pequeña: ~320 convocatorias, ~50 no cerradas] → asumido. El objetivo es montar la extracción; la cobertura crece con los boletines autonómicos, en otro cambio.
- [Texto largo: unas bases pueden tener 100.000 caracteres] → `TEXT` sin problema; no se manda a ningún LLM en este cambio.
- [Una referencia posterior apunta a un documento que no es de ayudas (por ejemplo, una ley general que deroga)] → se guarda igual como `modificacion`: es información de vigencia que interesa.

## Migration Plan

1. El usuario hace el backup (`backup_oceano_azul.bat`) y aplica `migrations/020_boe.sql`. Vuelta atrás: `DROP` de las cinco tablas y el CHECK de etapa de la 019, si no hay errores `boe`.
2. Ensayos, sin escritura: `boeBases.py --ensayo bases.csv` y `boeSumario.py --ensayo sumario.csv --desde <fecha>`. Se revisan juntos: vías, modificadoras, relaciones, filtro y textos de muestra. Se ajustan las constantes si hace falta.
3. Primera pasada con escritura: las bases de todas las convocatorias (unas 320 búsquedas con documento y el resto `sin_via`, sin peticiones) y el sumario desde la fecha acordada.
4. Pasos nuevos en `ejecutar_ingesta.bat`; fusión en `main` con sus tareas Robocorp.
5. Decidir, con el ensayo y los datos guardados, si el texto de las bases pasa a `documento_chunks` (cambio aparte).

## Open Questions

- Desde qué fecha leer el sumario en la primera pasada (por ejemplo, el 1 de enero de 2026: unos 250 días y unas 20.000 peticiones, varias horas en tandas de 30 días). Solo cambia el `--desde` de la primera ejecución.
