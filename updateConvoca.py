"""Recalcula el estado de vigencia de las convocatorias 'Abierta' y 'Pendiente'.

Con el paso de los días una 'Pendiente' pasa a 'Abierta' al llegar su fecha
de inicio, y una 'Abierta' (o 'Pendiente' ya vencida) pasa a 'Cerrada' al
superar su fecha de fin. El estado se calcula con la misma función que la
ingesta (resolucion_fechas.resolver_fechas), sobre las fechas ya guardadas.

Uso: python updateConvoca.py
"""
import logging
from datetime import datetime

from keywords import datBBDD
from keywords.registro_errores import Ejecucion
from keywords.resolucion_fechas import format_fecha, resolver_fechas

log = logging.getLogger('updateConvoca')


def updateConvocatorias():
    ahora = datetime.now()
    db = datBBDD.conect_database()
    ejecucion = Ejecucion(db, 'updateConvoca')
    cambios = {}
    try:
        try:
            filas = datBBDD.select_convocatorias_vigencia_temporal(db)
        except Exception as e:
            ejecucion.registrar('cierre', e)
            return
        log.info('Convocatorias Abierta/Pendiente a revisar: %d', len(filas))
        for row in filas:
            # Un fallo en una fila (fecha rara, UPDATE rechazado) se registra
            # y se sigue con la siguiente.
            try:
                nuevo = estado_actual(row, ahora)
                if nuevo != row['estado_vigencia']:
                    datBBDD.update_date(db, row['id'], nuevo)
                    clave = f"{row['estado_vigencia']} -> {nuevo}"
                    cambios[clave] = cambios.get(clave, 0) + 1
            except Exception as e:
                ejecucion.registrar('cierre', e, convocatoria_id=row['id'])
    finally:
        log.info('Cambios de estado: %s', cambios or 'ninguno')
        print(ejecucion.resumen())
        db.close()


def estado_actual(row, ahora: datetime) -> str:
    """Estado de vigencia de una fila de convocatorias a fecha `ahora`."""
    dat = {
        'fechaInicioSolicitud': row['fecha_inicio_solicitud'],
        'fechaFinSolicitud':    row['fecha_fin_solicitud'],
        'textInicio':           row['text_inicio'],
        'textFin':              row['text_fin'],
        'abierto':              row['abierto_indefinido'],
        'descripcion':          row['descripcion'],
    }
    fecha_recepcion = format_fecha(row['fecha_recepcion'])
    return resolver_fechas(dat, fecha_recepcion, ahora=ahora)['estadoVigencia']


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s %(levelname)s [%(name)s] %(message)s')
    updateConvocatorias()
