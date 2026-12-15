# anuncios-convocatorias Specification

## Purpose
Guardar en la base de datos los anuncios que BDNS asocia a cada convocatoria (extractos y otras publicaciones en diarios oficiales), con su texto legible, para tenerlos disponibles en la ficha y en futuros procesos.

## Requirements

### Requirement: Anuncios de cada convocatoria
Al guardar una convocatoria, cada elemento de su lista `anuncios` de BDNS SHALL guardarse como una fila de la tabla `anuncios`, identificada por la convocatoria y su `numAnuncio`, con:
- `titulo` y `titulo_leng`;
- `texto_html`: el texto tal como lo da BDNS;
- `texto`: el mismo texto en texto plano, sin etiquetas HTML, con las entidades decodificadas y un salto de línea entre párrafos;
- `texto_leng`: el texto en la otra lengua, en texto plano;
- `url`, `cve`, `diario_oficial` (`desDiarioOficial`) y `fecha_publicacion` (`datPublicacion`).

Los campos que BDNS da vacíos o `null` SHALL guardarse como NULL.

#### Scenario: Convocatoria con un anuncio
- **WHEN** se guarda la convocatoria 934425 y BDNS lista el anuncio 222621 con CVE `BOE-B-2026-33136`
- **THEN** existe una fila de `anuncios` de esa convocatoria con `num_anuncio = 222621`, `cve = 'BOE-B-2026-33136'`, `fecha_publicacion = 2026-10-10`, y su `texto` empieza por «Primero. Beneficiarios.» sin etiquetas `<p>`

#### Scenario: Convocatoria sin anuncios
- **WHEN** BDNS no lista anuncios de una convocatoria
- **THEN** la convocatoria no tiene filas en `anuncios`

### Requirement: Los anuncios siguen a BDNS
Cuando una convocatoria se vuelve a guardar:
- los anuncios que BDNS ya no lista SHALL borrarse;
- los que siguen SHALL actualizarse con lo que dé BDNS, y su `updated_at` SHALL cambiar solo si cambia algún dato;
- los nuevos SHALL insertarse.

Al borrar una convocatoria, sus anuncios SHALL borrarse con ella.

#### Scenario: BDNS añade un anuncio
- **WHEN** una convocatoria con un anuncio se revisa y BDNS lista ahora dos
- **THEN** la convocatoria tiene dos filas en `anuncios` y la primera conserva su `created_at`

#### Scenario: BDNS corrige el texto
- **WHEN** BDNS cambia el texto de un anuncio ya guardado
- **THEN** la fila guarda el texto nuevo y su `updated_at` cambia

#### Scenario: BDNS retira un anuncio
- **WHEN** una convocatoria con dos anuncios se revisa y BDNS lista solo uno
- **THEN** la fila del anuncio retirado se borra

### Requirement: Búsqueda en los anuncios
La tabla `anuncios` SHALL tener un índice de búsqueda de texto completo con la configuración `spanish` sobre el título y el texto plano.

#### Scenario: Índice de texto completo
- **WHEN** se aplica la migración 017
- **THEN** existe un índice GIN sobre `to_tsvector('spanish', …)` del título y el texto de `anuncios`
