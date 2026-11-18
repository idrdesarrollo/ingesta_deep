"""Tareas de carga: pasan el listado entero a procesar_convocatorias, una
convocatoria defectuosa no corta la ejecución y el resumen de errores sale
siempre por consola."""
import contextlib
import io
import unittest
from datetime import date, timedelta
from unittest import mock

import convocatorias
import convocatoriasFecha
import convRecientes
from keywords import datBBDD


class DbFalsa:
    def __init__(self):
        self.sentencias = []
        self.cerrada = False

    def query(self, sql, data=None):
        self.sentencias.append((sql, data))
        return []

    def ejecutar_lote(self, sql, filas, template=None):
        self.sentencias.append((sql, list(filas)))

    def close(self):
        self.cerrada = True

    def errores(self):
        return [d for s, d in self.sentencias if 'INSERT INTO errores_procesamiento' in s]


def detalle(codigo):
    return {'id': int(codigo), 'codigoBDNS': codigo, 'fechaRecepcion': '2026-09-01',
            'descripcion': f'Ayudas {codigo}', 'organo': {'nivel1': 'ESTADO'},
            'tipoConvocatoria': 'Concurrencia competitiva - canónica'}


TAREAS = [(convocatoriasFecha, 'Fechas', 'convocatoriasFecha'),
          (convRecientes, 'Recientes', 'convRecientes'),
          (convocatorias, 'Todas', 'convocatorias')]


class EjecutarBusquedaTest(unittest.TestCase):
    def ejecutar(self, modulo, codigos, procesar=None):
        db = DbFalsa()
        salida = io.StringIO()
        parches = [mock.patch.object(datBBDD, 'conect_database', return_value=db),
                   mock.patch.object(modulo.listar_convocatorias, 'traer_convocatorias',
                                     return_value=codigos)]
        if procesar is not None:
            parches.append(mock.patch.object(datBBDD, 'procesar_convocatorias',
                                             side_effect=procesar))
        with contextlib.ExitStack() as pila:
            simulados = [pila.enter_context(p) for p in parches]
            pila.enter_context(contextlib.redirect_stdout(salida))
            modulo.ejecutar_busqueda({'fechaDesde': '01/09/2026'})
        return db, simulados[-1], salida.getvalue()

    def test_una_llamada_con_el_listado(self):
        for modulo, tipe, _ in TAREAS:
            with self.subTest(modulo.__name__):
                db, procesar, _ = self.ejecutar(modulo, ['1', '2', '3'], procesar=lambda *a: {})
                procesar.assert_called_once()
                codigos, db_, tipe_, ejecucion = procesar.call_args.args
                esperado = ['1'] if modulo is convocatorias else ['1', '2', '3']
                self.assertEqual((list(codigos), db_, tipe_), (esperado, db, tipe))
                self.assertTrue(db.cerrada)

    def test_resumen_aunque_procesar_lance(self):
        for modulo, _, _ in TAREAS:
            with self.subTest(modulo.__name__):
                db = DbFalsa()
                salida = io.StringIO()
                with mock.patch.object(datBBDD, 'conect_database', return_value=db), \
                     mock.patch.object(modulo.listar_convocatorias, 'traer_convocatorias',
                                       return_value=['1']), \
                     mock.patch.object(datBBDD, 'procesar_convocatorias',
                                       side_effect=RuntimeError('fallo inesperado')), \
                     contextlib.redirect_stdout(salida), \
                     self.assertRaises(RuntimeError):
                    modulo.ejecutar_busqueda({})
                self.assertIn('0 errores registrados', salida.getvalue())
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


class RangoRecientesTest(unittest.TestCase):
    HOY = date(2026, 11, 17)

    def test_ejecucion_diaria_normal_repite_el_margen(self):
        self.assertEqual(convRecientes.rango(date(2026, 11, 16), self.HOY),
                         (date(2026, 11, 14), self.HOY, None))

    def test_dias_sin_ejecutar_se_recogen(self):
        self.assertEqual(convRecientes.rango(date(2026, 11, 11), self.HOY)[:2],
                         (date(2026, 11, 9), self.HOY))

    def test_al_menos_desde_ayer(self):
        self.assertEqual(convRecientes.rango(self.HOY, self.HOY)[0], date(2026, 11, 15))
        with mock.patch.object(convRecientes, 'MARGEN_DIAS', 0):
            self.assertEqual(convRecientes.rango(self.HOY, self.HOY)[0], date(2026, 11, 16))

    def test_tope_de_dias_con_aviso(self):
        desde, hasta, aviso = convRecientes.rango(date(2026, 6, 1), self.HOY)
        self.assertEqual(desde, self.HOY - timedelta(days=convRecientes.MAX_DIAS))
        self.assertIn('convocatoriasFecha.py --desde 30/05/2026', aviso)

    def test_base_vacia(self):
        desde, _, aviso = convRecientes.rango(None, self.HOY)
        self.assertEqual(desde, self.HOY - timedelta(days=convRecientes.MAX_DIAS))
        self.assertIn('[AVISO]', aviso)

    def test_desde_forzado_sin_tope(self):
        self.assertEqual(convRecientes.rango(date(2026, 11, 16), self.HOY, date(2026, 1, 1)),
                         (date(2026, 1, 1), self.HOY, None))

    def test_parametros_y_fechas_futuras_fuera(self):
        db = DbFalsa()
        db.query = mock.Mock(return_value=[[date(2026, 11, 11)]])
        with mock.patch.object(datBBDD, 'conect_database', return_value=db),              mock.patch.object(convRecientes, 'ejecutar_busqueda') as busqueda,              contextlib.redirect_stdout(io.StringIO()):
            convRecientes.convRecientes(hoy=self.HOY)
        sql, = db.query.call_args.args
        self.assertIn('fecha_recepcion <= %s', sql)
        self.assertEqual(db.query.call_args.kwargs['data'], (self.HOY,))
        self.assertTrue(db.cerrada)
        params = busqueda.call_args.kwargs['parametro']
        self.assertEqual((params['fechaDesde'], params['fechaHasta']), ('09/11/2026', '17/11/2026'))

    def test_desde_forzado_no_consulta_la_base(self):
        with mock.patch.object(datBBDD, 'conect_database') as conectar,              mock.patch.object(convRecientes, 'ejecutar_busqueda') as busqueda,              contextlib.redirect_stdout(io.StringIO()):
            convRecientes.convRecientes(desde=date(2026, 10, 1), hoy=self.HOY)
        conectar.assert_not_called()
        self.assertEqual(busqueda.call_args.kwargs['parametro']['fechaDesde'], '01/10/2026')


class CargaRealTest(unittest.TestCase):
    """Camino real de procesar_convocatorias con BDNS, el modelo y la
    creación de órganos simulados."""

    def setUp(self):
        datBBDD.reiniciar_cache()
        self.addCleanup(datBBDD.reiniciar_cache)
        modelo = mock.Mock()
        modelo.encode.side_effect = lambda textos, normalize_embeddings: [[0.5]] * len(textos)
        mock.patch.object(datBBDD._embedder, '_get_model', return_value=modelo).start()
        mock.patch.object(datBBDD, '_insertar_organo', return_value=[1, None]).start()
        self.addCleanup(mock.patch.stopall)

    def test_una_convocatoria_que_lanza_no_corta_la_carga(self):
        def get(url, params, timeout):
            r = mock.Mock(status_code=200)
            dat = detalle(params['numConv'])
            if params['numConv'] == '2':
                del dat['organo']                       # KeyError al prepararla
            r.json.return_value = dat
            return r

        db = DbFalsa()
        salida = io.StringIO()
        with mock.patch.object(datBBDD, 'conect_database', return_value=db), \
             mock.patch.object(convocatoriasFecha.listar_convocatorias, 'traer_convocatorias',
                               return_value=['1', '2', '3', '4']), \
             mock.patch.object(datBBDD.requests, 'get', side_effect=get) as peticion, \
             contextlib.redirect_stdout(salida):
            convocatoriasFecha.ejecutar_busqueda({'fechaDesde': '01/09/2026'})

        self.assertEqual([c.kwargs['params']['numConv'] for c in peticion.call_args_list],
                         ['1', '2', '3', '4'])
        upserts = [f for s, f in db.sentencias if s.lstrip().startswith('INSERT INTO convocatorias')]
        self.assertEqual([f[0] for f in upserts[0]], [1, 3, 4])
        errores = db.errores()
        self.assertEqual(len(errores), 1)
        self.assertEqual(errores[0][1:4], ('convocatoriasFecha', 'upsert', '2'))
        ejecucion_id = errores[0][0]
        self.assertIn(f'ejecución {ejecucion_id}: 1 errores registrados', salida.getvalue())
        self.assertTrue(db.cerrada)


if __name__ == '__main__':
    unittest.main()
