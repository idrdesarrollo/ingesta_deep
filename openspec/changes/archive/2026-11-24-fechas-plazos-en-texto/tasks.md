# Tasks

## 1. Preparación

- [x] 1.1 Preguntar al usuario qué hacer con el trabajo sin commit del resumen (rama `resumen-titulo-convocatorias`): commit en su rama o dejarlo aparte. Después, crear la rama `fechas-plazos-en-texto`. Verificar con `git status` que la rama nueva no arrastra archivos del resumen.
- [x] 1.2 Guardar la salida del analizador ACTUAL para todas las convocatorias.
  - Script de solo lectura en el scratchpad (`SET default_transaction_read_only = on`).
  - Para cada fila, `resolver_fechas()` con:
    - `fechaInicioSolicitud = fechaFinSolicitud = None`;
    - los textos y `abierto_indefinido` guardados;
    - `fecha_recepcion`;
    - `ahora = 2026-11-12`.
  - CSV con `codigo_bdns`, fechas, estado y textos.

  Verificar que el CSV tiene tantas filas como `SELECT count(*) FROM convocatorias`.

## 2. Tests de lo que ya funciona

- [x] 2.1 Crear `tests/test_resolucion_fechas.py` con el comportamiento actual que debe mantenerse:
  - la fecha de BDNS manda sobre el texto;
  - textos nulos y de otro hecho («NO PROCEDE», «Firma convenio»);
  - fechas `DD/MM/AAAA` y «D de mes de AAAA» en castellano y catalán;
  - «10 días hábiles desde la publicación» y «Un mes desde la publicación»;
  - «Día siguiente a la publicación» en el inicio;
  - estados `Pendiente`, `Abierta` el último día, `Cerrada`, `Indefinida` y `SinDatos`.

  Verificar que pasa contra el código actual, sin tocarlo: `.venv\Scripts\python.exe -m unittest tests.test_resolucion_fechas`.

## 3. Analizador (`keywords/resolucion_fechas.py`)

- [x] 3.1 Añadir la normalización del texto (minúsculas, sin tildes, espacios colapsados) y `_duracion` según D1:
  - en cifras, en letra (es/ca/gl, del 1 al 30 y decenas hasta 90, compuestas habituales) y mixta con paréntesis («Quince (15)», «10 (diez)», «Diez días (10)»);
  - unidades días, «hábiles»/«naturales» sueltos, meses y años;
  - ordinales («15º», de «décimo» a «trigésimo», «desè», «quinzè», «vintè»).

  Verificar con tests de cada forma de la spec (requisitos «Duraciones…» y «Ordinales») y de los falsos positivos: «un plazo de», «10» suelto, «Durante los días días naturales».
- [x] 3.2 Añadir `_referencia` (D1) y el orden de resolución de D2 en `resolver_fechas()`. Quitar `_RE_X_DIAS`, `_RE_MESES_PUBLICACION`, `_RE_DIAS_INICIO`, `_RE_MESES_INICIO` y `_NUMEROS_PALABRA`; hábiles × 1,4 en una sola función. La firma y las claves del resultado no cambian.

  Verificar con tests de cada escenario de los requisitos «Desde cuándo se cuenta la duración», «"Día siguiente" no es una fecha de fin si hay duración» y «Estado de vigencia». Los de 2.1 y `tests.test_update_convoca` deben seguir en verde.
- [x] 3.3 Fechas explícitas: formato `AAAA-MM-DD` (con hora o sin ella), meses en gallego que faltan y «setiembre». La fecha explícita va antes que el filtro de hechos (D2): «Hasta el 31/12/2026 o hasta agotar el presupuesto» da fecha. `_RE_FECHA_TEXTO` y `_RE_MES_ANO` se construyen desde `_MESES`. Verificar con los escenarios del requisito «Fechas explícitas en el texto», incluidas las fechas imposibles.
- [x] 3.4 Añadir a `tests/test_resolucion_fechas.py` una tabla de textos reales de la base, con su fecha esperada, al menos uno por forma:
  - «20 dies hàbils a comptar des de l'endemà…»;
  - «QUINCE (15) DÍAS HÁBILES contados desde el día siguiente…»;
  - «Diez días (10) naturales…»;
  - «A LOS DIEZ DÍAS HÁBILES»;
  - «15 Dies Hàbils»;
  - «01 Mesos»;
  - «Treinta días hábiles desde el inicio»;
  - «Décimo día hábil contado a partir del día siguiente…»;
  - «Desè dia hàbil a partir de l'endemà…»;
  - «20 días hábiles posteriores a la publicación del extracto en el BOC»;
  - «Un año desde la publicación de la convocatoria en el DOE»;
  - «10 días hábiles desde la notificación…» (sin fecha).

  Verificar que pasa.
- [x] 3.5 Repetir el script de 1.2 con el código nuevo y comparar los dos CSV por `codigo_bdns`. Informe con:
  - **cambios dentro de la huella del fallo** (fin NULL, o recepción + 1 con duración): esperados, con recuento por transición de estado;
  - **cambios fuera de la huella:** listados uno a uno.

  Verificar que el usuario revisa la lista de fuera de la huella: o se corrige el analizador, o se aceptan explícitamente.
- [x] 3.6 Actualizar `CLAUDE.md`:
  - **Mapa del código:** `resolucion_fechas.py` reconoce duraciones y ordinales en es/ca/gl con una sola gramática.
  - **Trampas conocidas:**
    - no añadir otra regex de duración: se extiende `_duracion`;
    - la regla «día siguiente» solo vale sin duración.

  Pasar la suite completa: `.venv\Scripts\python.exe -m unittest discover tests`, todo en verde.

## 4. Recálculo de lo guardado (`scripts/recalcular_plazos.py`)

- [x] 4.1 Crear `scripts/recalcular_plazos.py` según D3 y D5.
  - **Opciones:** `--csv` obligatoria, `--aplicar`, `--codigo`.
  - **Candidatas:** con `text_fin`, fin NULL (cualquier texto) o fin igual a recepción + 1 con duración u ordinal (`_duracion`).
  - **Cálculo:** fin tratado como ausente; inicio guardado si no está vacío.
  - **Escritura:** UPDATE solo de las que cambian, con `fecha_fin_solicitud IS NOT DISTINCT FROM` lo leído, y commit por lote de 500.
  - **Ensayo:** sesión de solo lectura.
  - **Errores:** `Ejecucion(db, 'recalcularPlazos')`, etapa `cierre`.
  - **Al final:** recuento por transición.

  Verificar con `tests/test_recalcular_plazos.py`, con conexión falsa:
  - la selección: fin NULL entra siempre; fin = recepción + 1 solo con duración; otra fecha de fin, nunca;
  - el diccionario lleva `fechaFinSolicitud = None` y el inicio guardado;
  - no hay UPDATE para las que no cambian, ni ningún UPDATE ni commit en el ensayo;
  - el SQL lleva la guarda `IS NOT DISTINCT FROM`;
  - las columnas del CSV (antes, después, cambia);
  - un fallo en una fila se registra y se sigue con la siguiente.
- [x] 4.2 Añadir `scripts/recalcular_plazos.py` al mapa del código de `CLAUDE.md`: qué hace, que el ensayo es lo de por defecto y que es de una vez. Pasar la suite completa.
- [x] 4.3 Con el visto bueno del usuario, lanzar el ensayo contra la base real:

  ```
  python scripts/recalcular_plazos.py --csv output/recalculo_plazos_ensayo.csv
  ```

  Enseñar al usuario el recuento por transición, una muestra al azar de 30 filas y todas las `Cerrada → Abierta`. Verificar que la base no ha cambiado (mismo recuento por estado antes y después) y que el usuario aprueba el CSV.
## 5. Origen de cada fecha (D4, D6)

- [x] 5.1 Migración `migrations/014_convocatorias_origen_fechas.sql` (cabecera, `BEGIN;`…`COMMIT;`, `DO $$` de verificación): `fecha_inicio_origen` y `fecha_fin_origen` con su `CHECK` y comentario. Actualizar `schema_init.sql`. No ejecutarla todavía.
- [x] 5.2 `resolver_fechas()` devuelve `inicioOrigen` y `finOrigen` (`bdns`, `texto`, `calculada` o `None`) en lugar de `inicioEsEstimado` y `finEsEstimado`. Verificar con los escenarios del requisito «Origen de cada fecha».
- [x] 5.3 `datBBDD`: el UPSERT guarda los dos orígenes (insert y update). Verificar con los tests de `datBBDD` que la fila lleva el origen.
- [x] 5.4 `scripts/recalcular_plazos.py` según D6:
  - lee todas las convocatorias, con sus orígenes;
  - deduce el origen de las fechas que no lo tienen (inicio primero, luego fin), con el analizador anterior (`git show ee31e90:…`) y el actual;
  - una fecha de fin `bdns` nunca es candidata;
  - escribe fechas, orígenes y estado de las que cambian, con la guarda `IS NOT DISTINCT FROM` también en los orígenes;
  - el CSV lleva los orígenes antes y después.

  Verificar con `tests/test_recalcular_plazos.py` (los dos escenarios de origen de la spec, el de fin `bdns` igual a recepción + 1, y que una segunda pasada no cambia nada).
- [x] 5.5 `CLAUDE.md`: las columnas de origen, la regla «la fecha de BDNS manda» y que `schema_init.sql` incluye la 014. Pasar la suite completa.
- [x] 5.6 Ensayo de nuevo contra la base real y muestra de 200 convocatorias con fecha contra el detalle de BDNS (solo lectura). Enseñar al usuario el recuento de orígenes, las transiciones y los aciertos de la muestra.
- [x] 5.7 Recordar el `pg_dump` y dar al usuario el comando de la migración 014: la ejecuta él (regla de `CLAUDE.md`). Verificar después, en solo lectura, que existen las dos columnas.
- [x] 5.8 Dar al usuario el comando para aplicar; lo ejecuta él:

  ```
  python scripts/recalcular_plazos.py --csv output/recalculo_plazos_aplicado.csv --aplicar
  ```

  Verificar:
  - el recuento por transición coincide con el del ensayo;
  - una segunda ejecución en ensayo no propone cambios;
  - `SELECT estado_vigencia, count(*) FROM convocatorias GROUP BY 1` refleja las transiciones.

## 6. Cierre

- [x] 6.1 Mostrar el diff de la rama `fechas-plazos-en-texto` y esperar la aprobación del usuario antes del commit. Verificar que no entran `.env` ni CSV de `output/`. Recordar que, con esto aplicado, se puede retomar la tarea 3.4 de `resumen-titulo-convocatorias`.
