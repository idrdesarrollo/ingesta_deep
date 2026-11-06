"""Refresca desde BDNS las convocatorias abiertas/pendientes/indefinidas.

Una convocatoria se marca 'Cerrada' solo si BDNS dice que ya no existe (204)
o que no es canónica. Si BDNS falla, no se toca su estado: el error queda
registrado en errores_procesamiento (etapa 'descarga') para reprocesarla.

Uso: python updateInfo.py
"""
from keywords import datBBDD
from keywords.registro_errores import Ejecucion


def updateInfo():
    db = datBBDD.conect_database()
    ejecucion = Ejecucion(db, 'updateInfo')
    try:
        try:
            filas = datBBDD.select_convocatorias_abiertas(db)
        except Exception as e:
            ejecucion.registrar('cierre', e)
            return
        resultados = datBBDD.procesar_convocatorias(
            [str(row['codigo_bdns']) for row in filas], db, 'UPDATE', ejecucion)
        for row in filas:
            if resultados.get(str(row['codigo_bdns'])) in ('no_canonica', 'no_existe'):
                try:
                    datBBDD.update_date(db, row['id'])
                except Exception as e:
                    ejecucion.registrar('cierre', e, codigo_bdns=row['codigo_bdns'],
                                        convocatoria_id=row['id'])
    finally:
        print(ejecucion.resumen())
        db.close()


if __name__ == '__main__':
    updateInfo()
