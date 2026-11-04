"""Registro de errores en datBBDD: databaseInsert, consultar_convotaria y
_update_documentos. Sin red ni base de datos: requests.get, scorer y
embedder se simulan y la base de datos es un objeto falso."""
import unittest
from unittest import mock

import requests

from keywords import datBBDD


class DbFalsa:
    def __init__(self, existe=False, falla_upsert=False):
        self.sentencias = []
        self.existe = existe
        self.falla_upsert = falla_upsert

    def query(self, sql, data=None):
        self.sentencias.append((sql, data))
        sql = sql.strip()
        if sql.startswith('SELECT 1 FROM convocatorias'):
            return [(1,)] if self.existe else []
        if sql.startswith('SELECT'):
            return [(7, 123)]           # órgano / catálogo ya existentes
        if self.falla_upsert and sql.startswith('INSERT INTO convocatorias'):
            raise ValueError('violación de restricción')
        return None

    def sql(self, prefijo):
        return [(s, d) for s, d in self.sentencias if s.strip().startswith(prefijo)]


def detalle(documentos=None, tipo='Concurrencia competitiva - canónica'):
    return {
        'id': 900123, 'codigoBDNS': '123456', 'numeroConvocatoria': '123456',
        'fechaRecepcion': '2026-01-10', 'descripcion': 'Ayudas de prueba',
        'tipoConvocatoria': tipo, 'organo': {'nivel1': 'ESTADO', 'nivel2': 'M', 'nivel3': 'D'},
        'documentos': documentos if documentos is not None else [],
    }


def respuesta(status=200, dat=None):
    r = mock.Mock(status_code=status)
    r.json.return_value = dat if dat is not None else detalle()
    return r


class DatabaseInsertTest(unittest.TestCase):
    def setUp(self):
        self.scorer = mock.patch.object(datBBDD, '_scorer').start()
        self.embedder = mock.patch.object(datBBDD, '_embedder').start()
        self.addCleanup(mock.patch.stopall)
        self.ejecucion = mock.Mock()

    def test_fallo_de_scoring_se_registra_y_sigue_con_el_embedding(self):
        error = RuntimeError('config activa ausente')
        self.scorer.calcular_y_guardar.side_effect = error
        db = DbFalsa()

        self.assertIs(datBBDD.databaseInsert(detalle(), db, 'Fechas', self.ejecucion), False)

        self.assertEqual(len(db.sql('INSERT INTO convocatorias')), 1)   # UPSERT hecho
        self.embedder.calcular_y_guardar.assert_called_once()
        self.ejecucion.registrar.assert_called_once_with(
            'scoring', error, codigo_bdns='123456', convocatoria_id=900123)

    def test_fallo_de_embedding_se_registra(self):
        self.embedder.calcular_y_guardar.side_effect = RuntimeError('sin modelo')
        self.assertIs(datBBDD.databaseInsert(detalle(), DbFalsa(), 'Fechas', self.ejecucion), False)
        self.assertEqual(self.ejecucion.registrar.call_args.args[0], 'embedding')

    def test_todo_bien_devuelve_true(self):
        self.assertIs(datBBDD.databaseInsert(detalle(), DbFalsa(), 'Todas', self.ejecucion), True)
        self.ejecucion.registrar.assert_not_called()

    def test_recientes_ya_existente_devuelve_none(self):
        db = DbFalsa(existe=True)
        self.assertIsNone(datBBDD.databaseInsert(detalle(), db, 'Recientes', self.ejecucion))
        self.assertEqual(db.sql('INSERT INTO convocatorias'), [])
        self.scorer.calcular_y_guardar.assert_not_called()


class ConsultarConvocatoriaTest(unittest.TestCase):
    def setUp(self):
        self.get = mock.patch.object(datBBDD.requests, 'get').start()
        self.scorer = mock.patch.object(datBBDD, '_scorer').start()
        self.embedder = mock.patch.object(datBBDD, '_embedder').start()
        self.addCleanup(mock.patch.stopall)
        self.ejecucion = mock.Mock()

    def consultar(self, db=None, tipe='Fechas'):
        return datBBDD.consultar_convotaria('123456', db or DbFalsa(), tipe, self.ejecucion)

    def test_500_es_error_con_http_status(self):
        self.get.return_value = respuesta(500)
        self.assertEqual(self.consultar(), 'error')
        self.ejecucion.registrar.assert_called_once()
        args, kwargs = self.ejecucion.registrar.call_args
        self.assertEqual(args[0], 'descarga')
        self.assertEqual(kwargs['http_status'], 500)
        self.assertEqual(kwargs['tipo_error'], 'HTTP 500')
        self.assertEqual(kwargs['codigo_bdns'], '123456')
        self.ejecucion.cerrar_pendientes.assert_not_called()

    def test_cinco_excepciones_registran_una_sola_fila(self):
        errores = [requests.ConnectionError(f'sin red {i}') for i in range(5)]
        self.get.side_effect = errores
        self.assertEqual(self.consultar(), 'error')
        self.assertEqual(self.get.call_count, 5)
        self.ejecucion.registrar.assert_called_once()
        args, kwargs = self.ejecucion.registrar.call_args
        self.assertEqual(args[:2], ('descarga', errores[-1]))
        self.assertEqual(kwargs['codigo_bdns'], '123456')

    def test_timeout_de_60_segundos(self):
        self.get.return_value = respuesta(204)
        self.consultar()
        self.assertEqual(self.get.call_args.kwargs['timeout'], 60)

    def test_no_canonica_sin_registro(self):
        self.get.return_value = respuesta(200, detalle(tipo='Concesión directa - instrumental'))
        db = DbFalsa()
        self.assertEqual(self.consultar(db), 'no_canonica')
        self.ejecucion.registrar.assert_not_called()
        self.ejecucion.cerrar_pendientes.assert_called_once_with('123456', 'descartado')
        self.assertEqual(db.sentencias, [])

    def test_204_descarta(self):
        self.get.return_value = respuesta(204)
        self.assertEqual(self.consultar(), 'no_existe')
        self.ejecucion.registrar.assert_not_called()
        self.ejecucion.cerrar_pendientes.assert_called_once_with('123456', 'descartado')

    def test_excepcion_en_el_upsert(self):
        self.get.return_value = respuesta(200)
        self.assertEqual(self.consultar(DbFalsa(falla_upsert=True)), 'error')
        args, kwargs = self.ejecucion.registrar.call_args
        self.assertEqual(args[0], 'upsert')
        self.assertIsInstance(args[1], ValueError)
        self.assertEqual(kwargs['codigo_bdns'], '123456')
        self.assertIsNone(kwargs['convocatoria_id'])     # la fila no existía: sin FK rota
        self.ejecucion.descartar_documentos_borrados.assert_not_called()
        self.ejecucion.cerrar_pendientes.assert_not_called()

    def test_excepcion_en_el_upsert_de_una_existente_guarda_su_id(self):
        self.get.return_value = respuesta(200)
        self.consultar(DbFalsa(existe=True, falla_upsert=True))
        self.assertEqual(self.ejecucion.registrar.call_args.kwargs['convocatoria_id'], 900123)

    def test_exito_resuelve_y_descarta_documentos_borrados(self):
        self.get.return_value = respuesta(200)
        self.assertEqual(self.consultar(), 'ok')
        self.ejecucion.registrar.assert_not_called()
        self.ejecucion.cerrar_pendientes.assert_called_once_with('123456', 'resuelto')
        self.ejecucion.descartar_documentos_borrados.assert_called_once_with(900123)

    def test_fallo_de_scoring_es_error_pero_descarta_documentos_borrados(self):
        self.get.return_value = respuesta(200)
        self.scorer.calcular_y_guardar.side_effect = RuntimeError('x')
        self.assertEqual(self.consultar(), 'error')
        self.ejecucion.descartar_documentos_borrados.assert_called_once_with(900123)
        self.ejecucion.cerrar_pendientes.assert_not_called()

    def test_recientes_ya_existente_es_ok_sin_cerrar_nada(self):
        self.get.return_value = respuesta(200)
        self.assertEqual(self.consultar(DbFalsa(existe=True), tipe='Recientes'), 'ok')
        self.ejecucion.cerrar_pendientes.assert_not_called()
        self.ejecucion.descartar_documentos_borrados.assert_not_called()

    def test_json_invalido_es_error_de_descarga(self):
        r = respuesta(200)
        r.json.side_effect = ValueError('no es JSON')
        self.get.return_value = r
        self.assertEqual(self.consultar(), 'error')
        self.assertEqual(self.ejecucion.registrar.call_args.args[0], 'descarga')


class UpdateDocumentosTest(unittest.TestCase):
    def test_lista_vacia_borra_todos(self):
        for documentos in ([], None):
            db = DbFalsa()
            dat = detalle()
            dat['documentos'] = documentos
            datBBDD._update_documentos(db, dat, 900123)
            self.assertEqual(db.sentencias, [
                ("DELETE FROM documentos WHERE convocatoria_id = %s", (900123,))])

    def test_sin_clave_documentos_borra_todos(self):
        db = DbFalsa()
        dat = detalle()
        del dat['documentos']
        datBBDD._update_documentos(db, dat, 900123)
        self.assertEqual(len(db.sql('DELETE FROM documentos WHERE convocatoria_id = %s')), 1)

    def test_con_documentos_mismo_comportamiento_que_antes(self):
        db = DbFalsa()
        dat = detalle(documentos=[{'id': 1, 'nombreFic': 'bases.pdf'},
                                  {'id': 2, 'nombreFic': 'anexo.pdf'}])
        datBBDD._update_documentos(db, dat, 900123)

        (sql_del, data_del), *inserts = db.sentencias
        self.assertIn('url <> ALL(%s)', sql_del)
        urls = data_del[1]
        self.assertEqual(data_del[0], 900123)
        self.assertEqual(len(urls), 2)
        self.assertTrue(urls[0].endswith('/convocatoria/123456/document/1'))
        self.assertEqual(len(inserts), 2)
        for sql, data in inserts:
            self.assertIn('ON CONFLICT (convocatoria_id, url) DO NOTHING', sql)
        self.assertEqual(inserts[1][1], (900123, 'anexo.pdf', urls[1]))


if __name__ == '__main__':
    unittest.main()
