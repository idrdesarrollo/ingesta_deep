"""Tarea: reprocesa las convocatorias con errores pendientes.

Vuelve a pedir a BDNS cada convocatoria con errores pendientes en etapas
reprocesables (descarga, upsert, anuncio, scoring, embedding) y rehace UPSERT,
scoring y embedding por el MISMO camino que la carga
(datBBDD.procesar_convocatorias, en lotes, modo 'Reproceso': guarda aunque
ya exista), con THROTTLE_SEGUNDOS entre cada dos peticiones a BDNS.
procesar_convocatorias cierra los errores según el resultado.

También vuelve a pedir las convocatorias con errores 'documento' pendientes
en documentos que no han llegado al tope (MAX_INTENTOS_DOCUMENTO): si BDNS
ya no lista el documento, datBBDD._guardar_documentos lo borra y su error pasa a
'descartado'. Si lo sigue listando, el error sigue 'pendiente' y lo
reintenta ingest_documentos.py.

No reprocesa (solo lista, para revisarlos a mano):
- los errores de 'listado' pendientes, con sus parámetros, para relanzar
  convocatoriasFecha.py con esas fechas;
- los documentos agotados (MAX_INTENTOS_DOCUMENTO o más errores pendientes).

Uso:
    python reprocesarErrores.py                     # hasta 200 convocatorias
    python reprocesarErrores.py --dry-run           # qué se reprocesaría
    python reprocesarErrores.py --codigo 123456     # solo esa convocatoria
    python reprocesarErrores.py --limite 50 --max-intentos 5
"""
import argparse
import time

from keywords import datBBDD
from keywords.registro_errores import (ETAPAS_REPROCESABLES, MAX_INTENTOS_DOCUMENTO,
                                       Ejecucion)

TAREA = 'reprocesarErrores'
LIMITE = 200
MAX_INTENTOS = 3
THROTTLE_SEGUNDOS = 0.5         # entre peticiones a BDNS, como resolverHistorial.py

# Candidatas al reproceso. `agotadas`: convocatorias que acumulan
# max_intentos errores pendientes producidos por el propio reproceso (se
# omiten, salvo con --codigo). `docs_vivos`: documentos por debajo del tope
# de la ingesta (los agotados no se seleccionan: se listan aparte).
_CTE_SELECCION = '''
    WITH pendientes AS (
        SELECT codigo_bdns, etapa, tarea, documento_id, created_at
        FROM errores_procesamiento
        WHERE estado = 'pendiente' AND codigo_bdns IS NOT NULL
          AND (%(codigo)s::text IS NULL OR codigo_bdns = %(codigo)s::text)
    ),
    agotadas AS (
        SELECT codigo_bdns FROM pendientes
        WHERE etapa = ANY(%(etapas)s)
        GROUP BY codigo_bdns
        HAVING %(max_intentos)s::int IS NOT NULL
           AND count(*) FILTER (WHERE tarea = %(tarea)s) >= %(max_intentos)s::int
    ),
    docs_vivos AS (
        SELECT documento_id FROM pendientes
        WHERE etapa = 'documento'
        GROUP BY documento_id
        HAVING count(*) < %(max_doc)s
    ),
    candidatas AS (
        SELECT codigo_bdns, created_at FROM pendientes WHERE etapa = ANY(%(etapas)s)
        UNION ALL
        SELECT codigo_bdns, created_at FROM pendientes
        WHERE etapa = 'documento' AND documento_id IN (SELECT documento_id FROM docs_vivos)
    )
'''

_SQL_SELECCION = _CTE_SELECCION + '''
    SELECT codigo_bdns, min(created_at) AS primer_error
    FROM candidatas
    WHERE codigo_bdns NOT IN (SELECT codigo_bdns FROM agotadas)
    GROUP BY codigo_bdns
    ORDER BY primer_error
    LIMIT %(limite)s
'''

_SQL_OMITIDAS = _CTE_SELECCION + '''
    SELECT count(*) FROM agotadas
'''

_SQL_LISTADO_PENDIENTE = '''
    SELECT id, created_at, tarea, mensaje, contexto
    FROM errores_procesamiento
    WHERE etapa = 'listado' AND estado = 'pendiente'
    ORDER BY created_at
'''

# Documentos agotados: su último error y cuántos pendientes acumula.
_SQL_DOCUMENTOS_AGOTADOS = '''
    SELECT documento_id, codigo_bdns, url, tipo_error, mensaje, n
    FROM (
        SELECT DISTINCT ON (documento_id)
               documento_id, codigo_bdns, contexto->>'url' AS url,
               tipo_error, mensaje, count(*) OVER (PARTITION BY documento_id) AS n
        FROM errores_procesamiento
        WHERE etapa = 'documento' AND estado = 'pendiente'
        ORDER BY documento_id, created_at DESC
    ) ultimo
    WHERE n >= %s
    ORDER BY documento_id
'''

_SQL_DOCUMENTOS_DESCARTADOS = '''
    SELECT count(*) FROM errores_procesamiento
    WHERE etapa = 'documento' AND estado = 'descartado' AND cerrado_por_ejecucion = %s
'''

# Pendientes que la ingesta aún reintentará (documentos por debajo del tope).
_SQL_DOCUMENTOS_PENDIENTES = '''
    SELECT count(*) FROM errores_procesamiento
    WHERE etapa = 'documento' AND estado = 'pendiente'
      AND documento_id IN (
          SELECT documento_id FROM errores_procesamiento
          WHERE etapa = 'documento' AND estado = 'pendiente'
          GROUP BY documento_id
          HAVING count(*) < %s)
'''


def parametros_seleccion(codigo=None, limite=LIMITE, max_intentos=MAX_INTENTOS) -> dict:
    """Con --codigo no se aplica el tope de intentos del reproceso."""
    return {
        'codigo': str(codigo) if codigo is not None else None,
        'etapas': list(ETAPAS_REPROCESABLES),
        'tarea': TAREA,
        'max_intentos': None if codigo is not None else max_intentos,
        'max_doc': MAX_INTENTOS_DOCUMENTO,
        'limite': limite,
    }


def reprocesar(db, *, codigo=None, limite=LIMITE, max_intentos=MAX_INTENTOS,
               dry_run=False, ejecucion=None, dormir=time.sleep) -> dict:
    """Ejecuta el reproceso y devuelve los contadores del resumen."""
    ejecucion = ejecucion or Ejecucion(db, TAREA)
    contadores = {'reprocesadas': 0, 'ok': 0, 'error': 0, 'no_existe': 0,
                  'no_canonica': 0, 'omitidas': 0,
                  'documentos_descartados': 0, 'documentos_pendientes': 0}

    if not dry_run:
        # Limpieza sin BDNS: documentos que ya no existen o que ya tienen chunks.
        ejecucion.descartar_documentos_borrados()
        ejecucion.resolver_documentos_con_chunks()

    params = parametros_seleccion(codigo, limite, max_intentos)
    codigos = [f['codigo_bdns'] for f in db.query(_SQL_SELECCION, data=params) or []]
    contadores['omitidas'] = _contar(db, _SQL_OMITIDAS, params)

    if dry_run:
        print(f'[dry-run] Se reprocesarían {len(codigos)} convocatorias '
              f'(omitidas por intentos: {contadores["omitidas"]}):')
        for c in codigos:
            print(f'  · {c}')
    else:
        print(f'Convocatorias a reprocesar: {len(codigos)}')
        resultados = datBBDD.procesar_convocatorias(codigos, db, 'Reproceso', ejecucion,
                                                    pausa=THROTTLE_SEGUNDOS, dormir=dormir)
        for i, c in enumerate(codigos):
            resultado = resultados[str(c)]
            contadores['reprocesadas'] += 1
            contadores[resultado] += 1
            print(f'  [{i + 1}/{len(codigos)}] {c}: {resultado}', flush=True)
        contadores['documentos_descartados'] = _contar(db, _SQL_DOCUMENTOS_DESCARTADOS,
                                                       (ejecucion.id,))

    contadores['documentos_pendientes'] = _contar(db, _SQL_DOCUMENTOS_PENDIENTES,
                                                  (MAX_INTENTOS_DOCUMENTO,))
    _imprimir_resumen(db, contadores, dry_run)
    return contadores


def _contar(db, sql, data=None) -> int:
    filas = db.query(sql, data=data)
    return int(filas[0][0]) if filas else 0


def _imprimir_resumen(db, c: dict, dry_run: bool) -> None:
    if not dry_run:
        print(f"Reprocesadas: {c['reprocesadas']} | resueltas: {c['ok']} | "
              f"siguen con error: {c['error']} | no_existe: {c['no_existe']} | "
              f"no_canonica: {c['no_canonica']} | omitidas por intentos: {c['omitidas']}")
        print(f"Errores 'documento' descartados: {c['documentos_descartados']}")
    print(f"Errores 'documento' pendientes (los reintenta ingest_documentos.py): "
          f"{c['documentos_pendientes']}")

    listados = db.query(_SQL_LISTADO_PENDIENTE) or []
    if listados:
        print(f"Errores de 'listado' pendientes ({len(listados)}): relanzar "
              f"convocatoriasFecha.py con estas fechas")
        for f in listados:
            ctx = f['contexto'] or {}
            p = ctx.get('params') or {}
            print(f"  · id={f['id']} {f['created_at']:%Y-%m-%d %H:%M} [{f['tarea']}] "
                  f"desde={p.get('fechaDesde')} hasta={p.get('fechaHasta')} "
                  f"página={ctx.get('pagina')}: {f['mensaje']}")

    agotados = db.query(_SQL_DOCUMENTOS_AGOTADOS, data=(MAX_INTENTOS_DOCUMENTO,)) or []
    if agotados:
        print(f"Documentos agotados ({len(agotados)}, {MAX_INTENTOS_DOCUMENTO}+ errores "
              f"pendientes; la ingesta ya no los intenta, revisar a mano):")
        for f in agotados:
            print(f"  · documento {f['documento_id']} (conv {f['codigo_bdns']}, "
                  f"{f['n']} errores) {f['url']}: [{f['tipo_error']}] {f['mensaje']}")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        description='Reprocesa las convocatorias con errores pendientes volviendo a pedirlas a BDNS.')
    parser.add_argument('--codigo', help='reprocesa solo esta convocatoria (codigo_bdns); '
                                         'no aplica el tope de intentos')
    parser.add_argument('--limite', type=int, default=LIMITE,
                        help=f'máximo de convocatorias por ejecución, empezando por las de '
                             f'error más antiguo (por defecto {LIMITE})')
    parser.add_argument('--max-intentos', type=int, default=MAX_INTENTOS,
                        help=f'omite las convocatorias con ya N errores pendientes del propio '
                             f'reproceso (por defecto {MAX_INTENTOS})')
    parser.add_argument('--dry-run', action='store_true',
                        help='lista lo que se reprocesaría, sin llamar a BDNS ni escribir nada')
    args = parser.parse_args(argv)

    db = datBBDD.conect_database()
    ejecucion = Ejecucion(db, TAREA)
    try:
        reprocesar(db, codigo=args.codigo, limite=args.limite,
                   max_intentos=args.max_intentos, dry_run=args.dry_run,
                   ejecucion=ejecucion)
    finally:
        print(ejecucion.resumen())
        db.close()


if __name__ == '__main__':
    main()
