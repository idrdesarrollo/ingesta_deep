"""Carga histórica completa de convocatorias.

Uso: python convocatorias.py
"""
from keywords import listar_convocatorias
from keywords import datBBDD
from keywords.registro_errores import Ejecucion


def convocatoriasAll():
    """Obtener todas las convocatorias"""
    params = {
        'order': 'fechaRecepcion',
        'direccion': 'desc',
        'vpd': 'GE',
        'pageSize' : 10000,
    }

    ejecutar_busqueda(parametro=params)


def ejecutar_busqueda(parametro):
    db = datBBDD.conect_database()
    ejecucion = Ejecucion(db, 'convocatorias')
    try:
        convocatorias = listar_convocatorias.traer_convocatorias(parametro, ejecucion)
        # [:1]: conserva el `break` que había (solo la primera del listado).
        # Pendiente de revisar aparte.
        datBBDD.procesar_convocatorias(convocatorias[:1], db, 'Todas', ejecucion)
    finally:
        print(ejecucion.resumen())
        db.close()


if __name__ == '__main__':
    convocatoriasAll()
