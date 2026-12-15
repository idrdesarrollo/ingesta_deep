"""Ejecución diaria: convocatorias recibidas desde la última guardada hasta hoy.

El rango empieza en la última fecha_recepcion guardada (hasta hoy: las
fechas futuras son datos erróneos) menos MARGEN_DIAS, por si ese día quedó a
medias; como mínimo desde ayer. Así, si el robot no se ejecuta unos días, la
siguiente ejecución recoge los que faltan. Repetir días ya cargados solo
cuesta el listado: en modo 'Recientes' solo se piden a BDNS las convocatorias
que no están guardadas. Como mucho MAX_DIAS hacia atrás (y también con la
base vacía); para más, convocatoriasFecha.py.

Uso:
    python convRecientes.py
    python convRecientes.py --desde 01/11/2026     # fuerza el inicio (dd/mm/aaaa)
"""
import argparse
from datetime import date, datetime, timedelta

from keywords import listar_convocatorias
from keywords import datBBDD
from keywords.registro_errores import Ejecucion

MARGEN_DIAS = 2     # días que se repiten antes de la última fecha guardada
MAX_DIAS = 60       # tope hacia atrás: más, con convocatoriasFecha.py

SQL_ULTIMA = 'SELECT max(fecha_recepcion) FROM convocatorias WHERE fecha_recepcion <= %s'


def rango(ultima, hoy: date, desde=None) -> tuple:
    """(desde, hasta, aviso). `ultima`: última fecha_recepcion guardada hasta
    hoy (None con la base vacía). `desde` forzado manda, sin tope. `aviso` es
    None o el texto para el log si se aplica el tope."""
    if desde is not None:
        return desde, hoy, None
    ayer = hoy - timedelta(days=1)
    tope = hoy - timedelta(days=MAX_DIAS)
    if ultima is None:
        return tope, hoy, f'[AVISO] Sin convocatorias guardadas: se traen los últimos {MAX_DIAS} días.'
    inicio = min(ultima - timedelta(days=MARGEN_DIAS), ayer)
    if inicio < tope:
        return tope, hoy, (f'[AVISO] La última convocatoria guardada es del {ultima:%d/%m/%Y}: se '
                           f'traen los últimos {MAX_DIAS} días. Para el resto: python '
                           f'convocatoriasFecha.py --desde {inicio:%d/%m/%Y} --hasta '
                           f'{tope:%d/%m/%Y}')
    return inicio, hoy, None


def ultima_recepcion(hoy: date):
    db = datBBDD.conect_database()
    try:
        fila = db.query(SQL_ULTIMA, data=(hoy,))
        return fila[0][0] if fila else None
    finally:
        db.close()


def convRecientes(desde=None, hoy=None):
    hoy = hoy or date.today()
    ultima = None if desde else ultima_recepcion(hoy)
    inicio, fin, aviso = rango(ultima, hoy, desde)
    if aviso:
        print(aviso)
    print(f'Rango: {inicio:%d/%m/%Y} - {fin:%d/%m/%Y}'
          + (f' (última guardada: {ultima:%d/%m/%Y})' if ultima else ''), flush=True)

    params = {
        'order': 'fechaRecepcion',
        'direccion': 'desc',
        'vpd': 'GE',
        'fechaDesde' : f'{inicio:%d/%m/%Y}',
        'fechaHasta' : f'{fin:%d/%m/%Y}',
        'tiposBeneficiario' : [4, 3, 2],
        'pageSize' : 10000,
    }

    ejecutar_busqueda(parametro=params)


def ejecutar_busqueda(parametro):
    db = datBBDD.conect_database()
    ejecucion = Ejecucion(db, 'convRecientes')
    try:
        convocatorias = listar_convocatorias.traer_convocatorias(parametro, ejecucion)
        # Modo Recientes: solo pide a BDNS las que no están ya guardadas.
        datBBDD.procesar_convocatorias(convocatorias, db, 'Recientes', ejecucion)
    finally:
        print(ejecucion.resumen())
        db.close()


def _fecha(texto: str) -> date:
    try:
        return datetime.strptime(texto, '%d/%m/%Y').date()
    except ValueError:
        raise argparse.ArgumentTypeError(f'fecha no válida (dd/mm/aaaa): {texto!r}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Convocatorias recibidas desde la última guardada.')
    parser.add_argument('--desde', type=_fecha, metavar='dd/mm/aaaa',
                        help='fuerza el inicio del rango (sin tope de días)')
    convRecientes(parser.parse_args().desde)
