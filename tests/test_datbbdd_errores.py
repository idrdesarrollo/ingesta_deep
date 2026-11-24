"""Registro de errores en datBBDD para una sola convocatoria:
consultar_convotaria (un lote de 1) y el guardado de documentos. Sin red ni
base de datos: requests.get y el modelo de embeddings se simulan, la base
de datos es un objeto falso y la ejecución un Mock (se comprueba qué se
registra y qué se cierra)."""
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
        sql = sql.strip()
        self.sentencias.append((sql, data))
        if sql.startswith('SELECT 1 FROM convocatorias'):
            return [(1,)] if self.existe else []
        if sql.startswith('SELECT codigo_bdns FROM convocatorias'):
            return [(c,) for c in data[0]] if self.existe else []
        if sql.startswith('SELECT') or 'RETURNING id' in sql:
            return [(7, 123)] if 'RETURNING id' in sql else []   # caché vacía
        return None

    def ejecutar_lote(self, sql, filas, template=None):
        filas = list(filas)
        if not filas:
            return None
        sql = sql.strip()
        self.sentencias.append((sql, filas))
        if self.falla_upsert and sql.startswith('INSERT INTO convocatorias'):
            raise ValueError('violación de restricción')
        return None

    def sql(self, prefijo):
        return [(s, d) for s, d in self.sentencias if s.startswith(prefijo)]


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


class Base(unittest.TestCase):
    def setUp(self):
        datBBDD.reiniciar_cache()
        self.addCleanup(datBBDD.reiniciar_cache)
        self.get = mock.patch.object(datBBDD.requests, 'get').start()
        modelo = mock.Mock()
        modelo.encode.side_effect = lambda textos, normalize_embeddings: [[0.5]] * len(textos)
        mock.patch.object(datBBDD._embedder, '_get_model', return_value=modelo).start()
        # Órgano nuevo: sin catálogo de órganos de BDNS (HTTP).
        mock.patch.object(datBBDD, '_insertar_organo', return_value=[7, None]).start()
        self.addCleanup(mock.patch.stopall)
        self.ejecucion = mock.Mock()

    def consultar(self, db=None, tipe='Fechas'):
        return datBBDD.consultar_convotaria('123456', db or DbFalsa(), tipe, self.ejecucion)

    def cerrados(self, estado):
        """Códigos cerrados con `estado` (los cierres llegan como listas, y
        una lista vacía no cierra nada)."""
        return [c for llamada in self.ejecucion.cerrar_pendientes.call_args_list
                if llamada.args[1] == estado for c in llamada.args[0]]

    def documentos_descartados(self):
        return [i for llamada in self.ejecucion.descartar_documentos_borrados.call_args_list
                for i in llamada.args[0]]


class GuardadoTest(Base):
    """Lo que antes cubría databaseInsert: scoring y embedding aislados."""

    def setUp(self):
        super().setUp()
        self.get.return_value = respuesta(200)

    def test_fallo_de_scoring_se_registra_y_sigue_con_el_embedding(self):
        error = RuntimeError('config activa ausente')
        db = DbFalsa()
        with mock.patch.object(datBBDD._scorer, 'guardar_lote', side_effect=error):
            self.assertEqual(self.consultar(db), 'error')

        self.assertEqual(len(db.sql('INSERT INTO convocatorias')), 1)   # UPSERT hecho
        self.assertEqual(len(db.sql('UPDATE convocatorias c SET embedding')), 1)
        self.ejecucion.registrar.assert_called_once_with(
            'scoring', error, codigo_bdns='123456', convocatoria_id=900123)

    def test_fallo_de_embedding_se_registra(self):
        db = DbFalsa()
        with mock.patch.object(datBBDD._embedder, 'calcular_lote',
                               side_effect=RuntimeError('sin modelo')):
            self.assertEqual(self.consultar(db), 'error')
        self.assertEqual(self.ejecucion.registrar.call_args.args[0], 'embedding')
        self.assertEqual(len(db.sql('WITH v (convocatoria_id')), 1)     # puntuada

    def test_todo_bien_es_ok(self):
        db = DbFalsa()
        self.assertEqual(self.consultar(db, tipe='Todas'), 'ok')
        self.ejecucion.registrar.assert_not_called()
        for prefijo in ('INSERT INTO convocatorias', 'DELETE FROM documentos',
                        'WITH v (convocatoria_id', 'UPDATE convocatorias c SET embedding'):
            self.assertEqual(len(db.sql(prefijo)), 1, prefijo)

    def test_recientes_ya_existente_no_pide_ni_escribe(self):
        db = DbFalsa(existe=True)
        self.assertEqual(self.consultar(db, tipe='Recientes'), 'ok')
        self.get.assert_not_called()
        self.assertEqual(db.sql('INSERT INTO convocatorias'), [])
        self.assertEqual(db.sql('WITH v (convocatoria_id'), [])


class ConsultarConvocatoriaTest(Base):
    def test_500_es_error_con_http_status(self):
        self.get.return_value = respuesta(500)
        self.assertEqual(self.consultar(), 'error')
        self.ejecucion.registrar.assert_called_once()
        args, kwargs = self.ejecucion.registrar.call_args
        self.assertEqual(args[0], 'descarga')
        self.assertEqual(kwargs['http_status'], 500)
        self.assertEqual(kwargs['tipo_error'], 'HTTP 500')
        self.assertEqual(kwargs['codigo_bdns'], '123456')
        self.assertEqual(self.cerrados('resuelto') + self.cerrados('descartado'), [])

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
        self.assertEqual(self.cerrados('descartado'), ['123456'])
        self.assertEqual(self.cerrados('resuelto'), [])
        # Solo la anotación: revisada_at sí (se pidió a BDNS), huella no.
        (sql, filas), = db.sentencias
        self.assertTrue(sql.startswith('UPDATE convocatorias c'))
        self.assertEqual(filas, [('123456', None)])

    def test_204_descarta(self):
        self.get.return_value = respuesta(204)
        self.assertEqual(self.consultar(), 'no_existe')
        self.ejecucion.registrar.assert_not_called()
        self.assertEqual(self.cerrados('descartado'), ['123456'])

    def test_excepcion_en_el_upsert(self):
        self.get.return_value = respuesta(200)
        self.assertEqual(self.consultar(DbFalsa(falla_upsert=True)), 'error')
        args, kwargs = self.ejecucion.registrar.call_args
        self.assertEqual(args[0], 'upsert')
        self.assertIsInstance(args[1], ValueError)
        self.assertEqual(kwargs['codigo_bdns'], '123456')
        self.assertIsNone(kwargs['convocatoria_id'])     # la fila no existía: sin FK rota
        self.assertEqual(self.documentos_descartados(), [])
        self.assertEqual(self.cerrados('resuelto') + self.cerrados('descartado'), [])

    def test_excepcion_en_el_upsert_de_una_existente_guarda_su_id(self):
        self.get.return_value = respuesta(200)
        self.consultar(DbFalsa(existe=True, falla_upsert=True))
        self.assertEqual(self.ejecucion.registrar.call_args.kwargs['convocatoria_id'], 900123)

    def test_excepcion_al_preparar_es_error_de_upsert(self):
        dat = detalle()
        del dat['organo']
        self.get.return_value = respuesta(200, dat)
        db = DbFalsa()
        self.assertEqual(self.consultar(db), 'error')
        args, kwargs = self.ejecucion.registrar.call_args
        self.assertEqual((args[0], type(args[1])), ('upsert', KeyError))
        self.assertEqual(db.sql('INSERT INTO convocatorias'), [])

    def test_exito_resuelve_y_descarta_documentos_borrados(self):
        self.get.return_value = respuesta(200)
        self.assertEqual(self.consultar(), 'ok')
        self.ejecucion.registrar.assert_not_called()
        self.assertEqual(self.cerrados('resuelto'), ['123456'])
        self.assertEqual(self.cerrados('descartado'), [])
        self.assertEqual(self.documentos_descartados(), [900123])

    def test_fallo_de_scoring_es_error_pero_descarta_documentos_borrados(self):
        self.get.return_value = respuesta(200)
        with mock.patch.object(datBBDD._scorer, 'calcular_resultado',
                               side_effect=RuntimeError('x')):
            self.assertEqual(self.consultar(), 'error')
        self.assertEqual(self.documentos_descartados(), [900123])
        self.assertEqual(self.cerrados('resuelto'), [])

    def test_recientes_ya_existente_es_ok_sin_cerrar_nada(self):
        self.get.return_value = respuesta(200)
        self.assertEqual(self.consultar(DbFalsa(existe=True), tipe='Recientes'), 'ok')
        self.assertEqual(self.cerrados('resuelto') + self.cerrados('descartado'), [])
        self.assertEqual(self.documentos_descartados(), [])

    def test_json_invalido_es_error_de_descarga(self):
        r = respuesta(200)
        r.json.side_effect = ValueError('no es JSON')
        self.get.return_value = r
        self.assertEqual(self.consultar(), 'error')
        self.assertEqual(self.ejecucion.registrar.call_args.args[0], 'descarga')


class GuardarDocumentosTest(unittest.TestCase):
    def guardar(self, dat):
        db = DbFalsa()
        datBBDD._guardar_documentos(db, [datBBDD._Conv('123456', dat)])
        return db

    def test_lista_vacia_borra_todos(self):
        for documentos in ([], None):
            dat = detalle()
            dat['documentos'] = documentos
            db = self.guardar(dat)
            (sql, filas), = db.sentencias            # solo el DELETE: sin INSERT
            self.assertIn('d.url <> ALL(v.urls)', sql)
            self.assertEqual(filas, [(900123, [])])  # <> ALL('{}') es cierto: borra todos

    def test_sin_clave_documentos_borra_todos(self):
        dat = detalle()
        del dat['documentos']
        db = self.guardar(dat)
        self.assertEqual(db.sql('DELETE FROM documentos'), [(mock.ANY, [(900123, [])])])
        self.assertEqual(db.sql('INSERT INTO documentos'), [])

    def test_con_documentos_mismo_comportamiento_que_antes(self):
        db = self.guardar(detalle(documentos=[{'id': 1, 'nombreFic': 'bases.pdf'},
                                              {'id': 2, 'nombreFic': 'anexo.pdf'}]))

        (sql_del, filas_del), (sql_ins, inserts) = db.sentencias
        self.assertTrue(sql_del.startswith('DELETE FROM documentos'))
        (conv_id, urls), = filas_del
        self.assertEqual(conv_id, 900123)
        self.assertEqual(len(urls), 2)
        self.assertTrue(urls[0].endswith('/convocatoria/123456/document/1'))
        self.assertIn('ON CONFLICT (convocatoria_id, url) DO NOTHING', sql_ins)
        self.assertEqual(len(inserts), 2)
        self.assertEqual(inserts[1], (900123, 'anexo.pdf', urls[1]))


if __name__ == '__main__':
    unittest.main()
