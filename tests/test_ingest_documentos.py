"""ingest_documentos.py sin fitz, torch ni sentence-transformers: la
descarga/extracción y el modelo se simulan y la conexión es falsa."""
import contextlib
import io
import sys
import unittest
from unittest import mock

import requests

import ingest_documentos as ingest
from keywords.registro_errores import Ejecucion

TEXTO = "Artículo 1. Objeto\n" + "Texto de las bases reguladoras. " * 20


class DbRegistro:
    """Conexión del registro (autocommit). Anota en `orden` cada sentencia."""

    def __init__(self, orden, falla=False):
        self.orden = orden
        self.sentencias = []
        self.falla = falla

    def query(self, sql, data=None):
        self.sentencias.append((sql, data))
        self.orden.append('registro:' + sql.split()[0])
        if self.falla:
            raise RuntimeError('registro caído')
        return []

    def errores(self):
        return [d for s, d in self.sentencias if 'INSERT INTO errores_procesamiento' in s]


class ConnFalsa:
    def __init__(self, orden, filas):
        self.orden = orden
        self.cur = mock.Mock()
        self.cur.fetchall.return_value = filas

    def cursor(self):
        return self.cur

    def commit(self):
        self.orden.append('commit')

    def rollback(self):
        self.orden.append('rollback')


class Modelo:
    def encode(self, textos, **kwargs):
        return [[0.0] * 3 for _ in textos]


def fila(doc_id):
    return (doc_id, 900123, '123456', f'https://bdns/doc/{doc_id}', f'doc{doc_id}.pdf')


def http_error(status):
    respuesta = mock.Mock(status_code=status)
    return requests.HTTPError(f'{status} Client Error', response=respuesta)


class ProcesarTest(unittest.TestCase):
    def procesar(self, filas, obtener, falla_registro=False):
        orden = []
        db = DbRegistro(orden, falla=falla_registro)
        ejecucion = Ejecucion(db, 'ingest_documentos')
        conn = ConnFalsa(orden, filas)
        with mock.patch.object(ingest, 'execute_batch',
                               side_effect=lambda cur, sql, f: orden.append(f'chunks:{f[0][0]}')), \
             contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()):
            ingest.procesar(conn, Modelo(), ejecucion, obtener=obtener)
        return db, conn, orden, ejecucion

    def test_404_registra_y_sigue_con_el_siguiente(self):
        def obtener(url):
            if url.endswith('/555'):
                raise http_error(404)
            return TEXTO

        db, _, orden, _ = self.procesar([fila(555), fila(556)], obtener)

        (data,) = db.errores()
        self.assertEqual(data[1:6], ('ingest_documentos', 'documento', '123456', 900123, 555))
        self.assertEqual(data[6], 'HTTPError')
        self.assertEqual(data[7], 404)
        self.assertIn('"url": "https://bdns/doc/555"', data[10])
        self.assertIn('"nombre": "doc555.pdf"', data[10])
        self.assertIn('rollback', orden)
        self.assertIn('chunks:556', orden)                 # el siguiente se procesó

    def test_sin_texto_registra_sin_texto_extraible(self):
        db, _, orden, _ = self.procesar([fila(7)], lambda url: '   ')
        (data,) = db.errores()
        self.assertEqual(data[6], 'SinTextoExtraible')
        self.assertIsNone(data[7])
        self.assertNotIn('commit', orden)

    def test_excepcion_de_extraccion_sin_http_status(self):
        def obtener(url):
            raise RuntimeError('PDF corrupto')
        db, _, _, _ = self.procesar([fila(8)], obtener)
        (data,) = db.errores()
        self.assertEqual((data[6], data[7]), ('RuntimeError', None))

    def test_exito_commit_y_luego_cierra_los_errores(self):
        db, _, orden, ejecucion = self.procesar([fila(9)], lambda url: TEXTO)
        self.assertEqual(db.errores(), [])
        self.assertEqual(orden, ['chunks:9', 'commit', 'registro:UPDATE'])
        sql, data = db.sentencias[-1]
        self.assertIn("e.etapa = 'documento'", sql)
        self.assertEqual(data, ('resuelto', ejecucion.id, 9))

    def test_un_fallo_al_registrar_no_corta_el_bucle(self):
        def obtener(url):
            raise http_error(500)
        db, _, orden, ejecucion = self.procesar([fila(1), fila(2), fila(3)], obtener,
                                               falla_registro=True)
        self.assertEqual(orden.count('rollback'), 3)
        self.assertEqual(ejecucion.errores, 3)


class SeleccionTest(unittest.TestCase):
    def test_la_consulta_excluye_agotados_y_descartados(self):
        sql, params = ingest.consulta_seleccion(None)
        self.assertIn('c.codigo_bdns', sql)
        self.assertIn("count(*) FILTER (WHERE e.estado = 'pendiente') >= %s", sql)
        self.assertIn("count(*) FILTER (WHERE e.estado = 'descartado') > 0", sql)
        self.assertIn('d.id NOT IN', sql)
        self.assertNotIn('LIMIT', sql)
        self.assertEqual(params, (3,))

    def test_limite_de_documentos(self):
        sql, params = ingest.consulta_seleccion('20')
        self.assertTrue(sql.rstrip().endswith('LIMIT %s'))
        self.assertEqual(params, (3, 20))

    def test_no_importa_dependencias_de_la_imagen(self):
        for modulo in ('fitz', 'torch', 'sentence_transformers'):
            self.assertNotIn(modulo, sys.modules.get('ingest_documentos').__dict__)


if __name__ == '__main__':
    unittest.main()
