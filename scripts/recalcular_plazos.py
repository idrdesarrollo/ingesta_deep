"""Recalcula las fechas de plazo mal estimadas y marca el origen de todas (tarea de una vez).

Cambio OpenSpec `fechas-plazos-en-texto`. Hace dos cosas en una pasada:

1. Origen de cada fecha (design.md, D6). Para las fechas guardadas sin
   fecha_inicio_origen / fecha_fin_origen (migración 014), sin pedir nada a
   BDNS: si la fecha coincide con la que el analizador anterior (`ee31e90`,
   con el que se cargó toda la base) o el actual sacan solo de los textos, es
   `calculada` (o `texto`, si estaba escrita en el texto); si no, es `bdns`.
   Primero el inicio y luego el fin: la base del fin es el inicio si es de BDNS.

2. Recálculo (D3). Hasta este cambio, keywords/resolucion_fechas.py no
   entendía la mayoría de plazos con duración y los guardaba con una de estas
   huellas: fin NULL (SinDatos o Indefinida) o fin = recepción + 1 (cerrada al
   día siguiente de llegar). Son candidatas, con text_fin:
   - fin NULL, sea cual sea el texto;
   - fin = recepción + 1 con una duración u ordinal en text_fin, salvo que el
     origen de ese fin sea `bdns`: una fecha de BDNS no se sustituye nunca.
   Se rehacen el fin, el inicio solo si estaba NULL, y el estado.

Solo se actualizan fecha_inicio_solicitud, fecha_fin_solicitud, sus dos
orígenes y estado_vigencia, y solo en las que cambia algo.

Uso (el ensayo es lo de por defecto: sesión de solo lectura):
    python scripts/recalcular_plazos.py --csv output/recalculo_plazos_ensayo.csv
    python scripts/recalcular_plazos.py --csv output/recalculo_plazos_aplicado.csv --aplicar
    python scripts/recalcular_plazos.py --csv output/x.csv --codigo 941582

El CSV de --aplicar guarda los valores anteriores: sirve para deshacer.
--aplicar escribe en la base: lo ejecuta el usuario, después del pg_dump y
de la migración 014.
"""
import argparse
import collections
import csv
import os
import subprocess
import sys
import types
from datetime import datetime, timedelta

from psycopg2.extras import DictCursor, execute_values

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
from keywords.db import conectar, conectar_transaccional  # noqa: E402
from keywords.registro_errores import Ejecucion  # noqa: E402
from keywords.resolucion_fechas import _duracion, _norm, format_fecha, resolver_fechas  # noqa: E402

TAREA = 'recalcularPlazos'
LOTE = 500
# Último commit con el analizador antiguo, con el que se cargó toda la base.
REF_ANTERIOR = 'ee31e90'

SQL_LEER = '''
    SELECT id, codigo_bdns, descripcion, fecha_recepcion, fecha_inicio_solicitud,
           fecha_fin_solicitud, fecha_inicio_origen, fecha_fin_origen,
           text_inicio, text_fin, abierto_indefinido, estado_vigencia
    FROM convocatorias
    WHERE (%(codigo)s::text IS NULL OR codigo_bdns = %(codigo)s::text)
    ORDER BY id
'''

# Solo si nadie ha tocado las fechas ni su origen desde que se leyeron (p. ej. la ingesta).
SQL_ACTUALIZAR = '''
    UPDATE convocatorias c
    SET fecha_inicio_solicitud = v.inicio, fecha_fin_solicitud = v.fin, estado_vigencia = v.estado,
        fecha_inicio_origen = v.inicio_origen, fecha_fin_origen = v.fin_origen
    FROM (VALUES %s) AS v(id, inicio, fin, estado, inicio_origen, fin_origen,
                          inicio_antes, fin_antes, inicio_origen_antes, fin_origen_antes)
    WHERE c.id = v.id
      AND c.fecha_fin_solicitud IS NOT DISTINCT FROM v.fin_antes
      AND c.fecha_inicio_solicitud IS NOT DISTINCT FROM v.inicio_antes
      AND c.fecha_inicio_origen IS NOT DISTINCT FROM v.inicio_origen_antes
      AND c.fecha_fin_origen IS NOT DISTINCT FROM v.fin_origen_antes
'''
PLANTILLA = '(%s, %s::date, %s::date, %s, %s, %s, %s::date, %s::date, %s, %s)'

CAMPOS_CSV = ['id', 'codigo_bdns', 'fecha_recepcion', 'text_inicio', 'text_fin',
              'inicio_antes', 'inicio_despues', 'inicio_origen_antes', 'inicio_origen_despues',
              'fin_antes', 'fin_despues', 'fin_origen_antes', 'fin_origen_despues',
              'estado_antes', 'estado_despues', 'candidata', 'cambia']

Nuevo = collections.namedtuple('Nuevo', 'inicio fin estado inicio_origen fin_origen candidata')


def argumentos(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n\n', 1)[0])
    p.add_argument('--csv', required=True, help='CSV con el antes y el después de cada convocatoria')
    p.add_argument('--aplicar', action='store_true', help='escribe en la base (sin esto, ensayo)')
    p.add_argument('--codigo', help='solo esta convocatoria (codigo_bdns)')
    return p.parse_args(argv)


def cargar_analizador_anterior(ref=REF_ANTERIOR):
    """resolver_fechas() del analizador antiguo, leído del historial de git."""
    ruta = f'{ref}:keywords/resolucion_fechas.py'
    codigo = subprocess.run(['git', 'show', ruta], cwd=RAIZ, check=True, capture_output=True,
                            text=True, encoding='utf-8').stdout
    modulo = types.ModuleType('resolucion_fechas_anterior')
    exec(compile(codigo, ruta, 'exec'), modulo.__dict__)  # noqa: S102 — código propio del repositorio
    return modulo.resolver_fechas


def _dia(valor):
    return valor.date() if isinstance(valor, datetime) else valor


def _iso(valor):
    return valor.isoformat() if valor is not None else None


def _desde_textos(resolver, fila, ahora, inicio=None):
    """Resultado de `resolver` con los textos guardados, sin fechas de BDNS
    (salvo el inicio, si se pasa: es la base del fin, como en la carga)."""
    dat = {'fechaInicioSolicitud': _iso(inicio), 'fechaFinSolicitud': None,
           'textInicio': fila['text_inicio'], 'textFin': fila['text_fin'],
           'abierto': fila['abierto_indefinido'], 'descripcion': fila['descripcion']}
    return resolver(dat, format_fecha(fila['fecha_recepcion']), ahora=ahora)


def _deducir(fecha, campo, anterior, actual):
    """Origen de una fecha guardada sin origen: `calculada`/`texto` si coincide
    con la que salía o sale de los textos; `bdns` si no."""
    if fecha is None:
        return None
    if fecha == _dia(actual[f'fecha{campo}']):
        return 'texto' if actual[f'{campo.lower()}Origen'] == 'texto' else 'calculada'
    if fecha == _dia(anterior[f'fecha{campo}']):
        return 'calculada'
    return 'bdns'


def origenes(fila, ahora, anterior):
    """(origen del inicio, origen del fin) de las fechas guardadas. Los que ya
    estaban guardados se respetan."""
    inicio, fin = fila['fecha_inicio_solicitud'], fila['fecha_fin_solicitud']
    o_inicio = fila['fecha_inicio_origen']
    if o_inicio is None and inicio is not None:
        o_inicio = _deducir(inicio, 'Inicio', _desde_textos(anterior, fila, ahora),
                            _desde_textos(resolver_fechas, fila, ahora))
    o_fin = fila['fecha_fin_origen']
    if o_fin is None and fin is not None:
        base = inicio if o_inicio == 'bdns' else None
        o_fin = _deducir(fin, 'Fin', _desde_textos(anterior, fila, ahora, base),
                         _desde_textos(resolver_fechas, fila, ahora, base))
    return o_inicio, o_fin


def es_candidata(fila, fin_origen) -> bool:
    if not (fila['text_fin'] or '').strip() or fin_origen == 'bdns':
        return False
    if fila['fecha_fin_solicitud'] is None:
        return True
    return (fila['fecha_fin_solicitud'] == fila['fecha_recepcion'] + timedelta(days=1)
            and _duracion(_norm(fila['text_fin'])) is not None)


def recalcular(fila, ahora, anterior) -> Nuevo:
    """Fechas, estado y orígenes nuevos de una convocatoria."""
    inicio, fin = fila['fecha_inicio_solicitud'], fila['fecha_fin_solicitud']
    o_inicio, o_fin = origenes(fila, ahora, anterior)
    if not es_candidata(fila, o_fin):
        return Nuevo(inicio, fin, fila['estado_vigencia'], o_inicio, o_fin, False)
    # El fin guardado se trata como ausente; el inicio guardado se conserva, con su origen.
    r = _desde_textos(resolver_fechas, fila, ahora, inicio)
    if inicio is None:
        inicio, o_inicio = _dia(r['fechaInicio']), r['inicioOrigen']
    return Nuevo(inicio, _dia(r['fechaFin']), r['estadoVigencia'], o_inicio, r['finOrigen'], True)


def _antes(fila) -> tuple:
    return (fila['fecha_inicio_solicitud'], fila['fecha_fin_solicitud'], fila['estado_vigencia'],
            fila['fecha_inicio_origen'], fila['fecha_fin_origen'])


def procesar(filas, ahora, anterior, registrar):
    """[(fila, Nuevo, cambia)] de todas las filas. Un fallo en una fila se
    pasa a registrar(error, fila) y se sigue con la siguiente."""
    resultados = []
    for fila in filas:
        try:
            nuevo = recalcular(fila, ahora, anterior)
            resultados.append((fila, nuevo, tuple(nuevo[:5]) != _antes(fila)))
        except Exception as e:  # noqa: BLE001 — se registra y se sigue
            registrar(e, fila)
    return resultados


def escribir_csv(ruta, resultados) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(ruta)), exist_ok=True)
    with open(ruta, 'w', encoding='utf-8', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=CAMPOS_CSV)
        w.writeheader()
        for fila, n, cambia in resultados:
            w.writerow({'id': fila['id'], 'codigo_bdns': fila['codigo_bdns'],
                        'fecha_recepcion': fila['fecha_recepcion'],
                        'text_inicio': fila['text_inicio'] or '', 'text_fin': fila['text_fin'] or '',
                        'inicio_antes': fila['fecha_inicio_solicitud'] or '', 'inicio_despues': n.inicio or '',
                        'inicio_origen_antes': fila['fecha_inicio_origen'] or '',
                        'inicio_origen_despues': n.inicio_origen or '',
                        'fin_antes': fila['fecha_fin_solicitud'] or '', 'fin_despues': n.fin or '',
                        'fin_origen_antes': fila['fecha_fin_origen'] or '',
                        'fin_origen_despues': n.fin_origen or '',
                        'estado_antes': fila['estado_vigencia'], 'estado_despues': n.estado,
                        'candidata': 'si' if n.candidata else 'no', 'cambia': 'si' if cambia else 'no'})


def aplicar(conn, cambios) -> int:
    """UPDATE de las que cambian, con commit por lote de LOTE. Devuelve las filas actualizadas."""
    actualizadas = 0
    for i in range(0, len(cambios), LOTE):
        valores = [(f['id'], n.inicio, n.fin, n.estado, n.inicio_origen, n.fin_origen, *_antes(f)[:2],
                    f['fecha_inicio_origen'], f['fecha_fin_origen'])
                   for f, n, _ in cambios[i:i + LOTE]]
        with conn.cursor() as cur:
            execute_values(cur, SQL_ACTUALIZAR, valores, template=PLANTILLA, page_size=len(valores))
            actualizadas += cur.rowcount
        conn.commit()
    return actualizadas


def transiciones(resultados) -> collections.Counter:
    return collections.Counter(f"{f['estado_vigencia']} -> {n.estado}"
                               for f, n, cambia in resultados if cambia and n.candidata)


def recuento_origenes(resultados) -> collections.Counter:
    c = collections.Counter()
    for _, n, _ in resultados:
        c[f'inicio {n.inicio_origen or "sin fecha"}'] += 1
        c[f'fin {n.fin_origen or "sin fecha"}'] += 1
    return c


def main(argv=None, *, conectar_tx=conectar_transaccional, conectar_registro=conectar, ahora=None,
         anterior=None):
    args = argumentos(argv)
    ahora = ahora or datetime.now()
    anterior = anterior or cargar_analizador_anterior()
    conn = conectar_tx()
    db_registro = None
    try:
        conn.set_session(readonly=not args.aplicar)
        with conn.cursor(cursor_factory=DictCursor) as cur:
            cur.execute(SQL_LEER, {'codigo': args.codigo})
            filas = cur.fetchall()
        conn.rollback()                     # cierra la transacción de lectura

        if args.aplicar:
            db_registro = conectar_registro()
            ejecucion = Ejecucion(db_registro, TAREA)

            def registrar(error, fila):
                ejecucion.registrar('cierre', error, codigo_bdns=fila['codigo_bdns'],
                                    convocatoria_id=fila['id'])
        else:
            def registrar(error, fila):
                print(f"[ERROR] {fila['codigo_bdns']}: {error!r}", file=sys.stderr)

        resultados = procesar(filas, ahora, anterior, registrar)
        escribir_csv(args.csv, resultados)
        cambios = [r for r in resultados if r[2]]
        candidatas = sum(1 for _, n, _ in resultados if n.candidata)
        print(f'Leídas: {len(filas)}; candidatas al recálculo: {candidatas}; cambian: {len(cambios)}')
        print('Fechas recalculadas, por transición de estado:')
        for transicion, n in transiciones(resultados).most_common():
            print(f'  {transicion}: {n}')
        print('Origen de las fechas después:')
        for origen, n in sorted(recuento_origenes(resultados).items()):
            print(f'  {origen}: {n}')

        if args.aplicar:
            print(f'Actualizadas: {aplicar(conn, cambios)} de {len(cambios)}')
            print(ejecucion.resumen())
        else:
            print(f'[ENSAYO] No se ha escrito nada. CSV: {args.csv}')
        return 0
    finally:
        conn.close()
        if db_registro is not None:
            db_registro.close()


if __name__ == '__main__':
    sys.exit(main())
