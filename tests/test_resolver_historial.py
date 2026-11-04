import json
import unittest
from unittest import mock

import resolverHistorial
from keywords import historial as historial_mod
from keywords.registro_errores import Ejecucion


class DbFalsa:
    def __init__(self):
        self.sentencias = []

    def query(self, sql, data=None):
        self.sentencias.append((sql, data))
        return []

    def con(self, texto):
        return [(s, d) for s, d in self.sentencias if texto in s]


def fila():
    f = {'id': 'sr-1', 'convocatoria_id': 900123, 'organo_id': 7, 'id_bdns_nivel3': 55,
         'descripcion': 'Ayudas 2026', 'v9_intentos': 1,
         'pesos_snapshot': json.dumps({'v9_historial': 1.3})}
    f.update({c: 3 for c in resolverHistorial._COLUMNAS_CRITERIOS})
    return f


class ResolverFilaTest(unittest.TestCase):
    def setUp(self):
        self.db = DbFalsa()
        self.ejecucion = Ejecucion(self.db, 'resolverHistorial')
        mock.patch.object(resolverHistorial, 'log').start()
        self.addCleanup(mock.patch.stopall)

    def test_error_de_bdns_registra_la_fila(self):
        error = historial_mod.HistorialBDNSError('status 503 buscando historial')
        with mock.patch.object(resolverHistorial, '_obtener_historial', side_effect=error):
            estado = resolverHistorial._resolver_fila(self.db, fila(), 1, 1, self.ejecucion)

        self.assertEqual(estado, 'error')
        self.assertEqual(len(self.db.con("SET v9_estado = 'error'")), 1)   # reintento propio intacto
        (_, data), = self.db.con('INSERT INTO errores_procesamiento')
        self.assertEqual(data[1:5], ('resolverHistorial', 'historial_v9', None, 900123))
        self.assertEqual(data[6], 'HistorialBDNSError')
        self.assertIn('status 503', data[8])
        self.assertEqual(json.loads(data[10])['intento'], 2)
        self.assertEqual(self.db.con('UPDATE errores_procesamiento'), [])

    def test_exito_cierra_los_pendientes_de_historial(self):
        resultado = {'criterios': {'v9_historial': 4}, 'score_raw': 40,
                     'score_pct': 72.7, 'nivel': 'oportunidad'}
        with mock.patch.object(resolverHistorial, '_obtener_historial',
                               return_value=({'n_similares': 3}, True)), \
             mock.patch.object(resolverHistorial.scorer, 'cargar_config_activa',
                               return_value=({}, {})), \
             mock.patch.object(resolverHistorial.scorer, 'recalcular_con_historial',
                               return_value=resultado):
            estado = resolverHistorial._resolver_fila(self.db, fila(), 1, 1, self.ejecucion)

        self.assertEqual(estado, 'calculado_cache')
        self.assertEqual(self.db.con('INSERT INTO errores_procesamiento'), [])
        (sql, data), = self.db.con('UPDATE errores_procesamiento')
        self.assertIn("e.etapa = 'historial_v9'", sql)
        self.assertEqual(data, ('resuelto', self.ejecucion.id, 900123))


if __name__ == '__main__':
    unittest.main()
