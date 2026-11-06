"""Ejecución diaria: convocatorias recibidas entre ayer y hoy.

Uso: python convRecientes.py
"""
from datetime import datetime, timedelta
from keywords import listar_convocatorias
from keywords import datBBDD
from keywords.registro_errores import Ejecucion


def convRecientes():
    fecha_reciente = datetime.now()
    fecha_anterior = fecha_reciente+timedelta(days=-1)
    fecha_reciente = datetime.strftime(fecha_reciente, '%d/%m/%Y')
    fecha_anterior = datetime.strftime(fecha_anterior, '%d/%m/%Y')

    params = {
        'order': 'fechaRecepcion',
        'direccion': 'desc',
        'vpd': 'GE',
        'fechaDesde' : f'{fecha_anterior}',
        'fechaHasta' : f'{fecha_reciente}',
        'tiposBeneficiario' : [4, 3],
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


if __name__ == '__main__':
    convRecientes()
