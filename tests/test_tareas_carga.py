"""Tareas de carga: una convocatoria defectuosa no corta la ejecución y el
resumen de errores sale siempre por consola."""
import contextlib
import io
import unittest
from unittest import mock

import convocatoriasFecha
from keywords import datBBDD


class DbFalsa:
    def __init__(self):
        self.sentencias = []
        self.cerrada = False

    def query(self, sql, data=None):
        self.sentencias.append((sql, data))
        return []

    def close(self):
        self.cerrada = True

    def errores(self):
        return [d for s, d in self.sentencias if 'INSERT INTO errores_procesamiento' in s]


def detalle(codigo):
    return {'id': int(codigo), 'codigoBDNS': codigo,
            'tipoConvocatoria': 'Concurrencia competitiva - canónica'}


class EjecutarBusquedaTest(unittest.TestCase):
    def ejecutar(self, codigos, insertar):
        db = DbFalsa()

        def get(url, params, timeout):
            r = mock.Mock(status_code=200)
            r.json.return_value = detalle(params['numConv'])
            return r

        salida = io.StringIO()
        with mock.patch.object(datBBDD, 'conect_database', return_value=db), \
             mock.patch.object(convocatoriasFecha.listar_convocatorias, 'traer_convocatorias',
                               return_value=codigos), \
             mock.patch.object(datBBDD.requests, 'get', side_effect=get), \
             mock.patch.object(datBBDD, 'databaseInsert', side_effect=insertar) as insert, \
             contextlib.redirect_stdout(salida):
            convocatoriasFecha.ejecutar_busqueda({'fechaDesde': '01/09/2026'})
        return db, insert, salida.getvalue()

    def test_una_convocatoria_que_lanza_no_corta_la_carga(self):
        def insertar(dat, db, tipe, ejecucion):
            if dat['codigoBDNS'] == '2':
                raise KeyError('organo')
            return True

        db, insert, salida = self.ejecutar(['1', '2', '3', '4'], insertar)

        self.assertEqual([c.kwargs['dat']['codigoBDNS'] for c in insert.call_args_list],
                         ['1', '2', '3', '4'])
        errores = db.errores()
        self.assertEqual(len(errores), 1)
        self.assertEqual(errores[0][1:4], ('convocatoriasFecha', 'upsert', '2'))
        ejecucion_id = errores[0][0]
        self.assertIn(f'ejecución {ejecucion_id}: 1 errores registrados', salida)
        self.assertTrue(db.cerrada)

    def test_resumen_aunque_la_tarea_aborte(self):
        db = DbFalsa()
        salida = io.StringIO()
        with mock.patch.object(datBBDD, 'conect_database', return_value=db), \
             mock.patch.object(convocatoriasFecha.listar_convocatorias, 'traer_convocatorias',
                               side_effect=RuntimeError('fallo inesperado')), \
             contextlib.redirect_stdout(salida), \
             self.assertRaises(RuntimeError):
            convocatoriasFecha.ejecutar_busqueda({})
        self.assertIn('0 errores registrados', salida.getvalue())
        self.assertTrue(db.cerrada)


if __name__ == '__main__':
    unittest.main()
