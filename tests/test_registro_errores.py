import contextlib
import io
import json
import unittest
import uuid

from keywords import registro_errores
from keywords.registro_errores import Ejecucion


class DbFalsa:
    """Registra las sentencias. `devolver` es lo que devuelve cada query;
    `falla` hace que todas lancen."""

    def __init__(self, devolver=None, falla=False):
        self.sentencias = []
        self.devolver = devolver
        self.falla = falla

    def query(self, sql, data=None):
        self.sentencias.append((sql, data))
        if self.falla:
            raise RuntimeError('base de datos caída')
        return self.devolver


def _excepcion_real():
    try:
        {}['falta']
    except KeyError as e:
        return e


class RegistrarTest(unittest.TestCase):
    def test_campos_desde_una_excepcion(self):
        db = DbFalsa()
        ej = Ejecucion(db, 'convocatoriasFecha')
        ej.registrar('upsert', _excepcion_real(), codigo_bdns=123456, convocatoria_id=99,
                     contexto={'pagina': 3})

        sql, data = db.sentencias[0]
        self.assertIn('INSERT INTO errores_procesamiento', sql)
        (ejecucion_id, tarea, etapa, codigo, conv_id, doc_id,
         tipo, http_status, mensaje, traza, contexto) = data
        self.assertEqual(ejecucion_id, ej.id)
        uuid.UUID(ejecucion_id)
        self.assertEqual((tarea, etapa, codigo, conv_id, doc_id),
                         ('convocatoriasFecha', 'upsert', '123456', 99, None))
        self.assertEqual(tipo, 'KeyError')
        self.assertIsNone(http_status)
        self.assertIn('falta', mensaje)
        self.assertIn('Traceback', traza)
        self.assertIn('KeyError', traza)
        self.assertEqual(json.loads(contexto), {'pagina': 3})

    def test_campos_desde_un_texto(self):
        db = DbFalsa()
        ej = Ejecucion(db, 'ingest_documentos')
        ej.registrar('documento', 'sin texto extraíble', tipo_error='SinTextoExtraible',
                     documento_id=555, http_status=None)

        data = db.sentencias[0][1]
        self.assertEqual(data[2], 'documento')
        self.assertEqual(data[5], 555)
        self.assertEqual(data[6], 'SinTextoExtraible')
        self.assertEqual(data[8], 'sin texto extraíble')
        self.assertIsNone(data[9])
        self.assertEqual(json.loads(data[10]), {})

    def test_texto_sin_tipo_error_no_lanza(self):
        db = DbFalsa()
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            Ejecucion(db, 't').registrar('descarga', 'BDNS respondió 500')
        self.assertEqual(db.sentencias, [])
        self.assertIn('tipo_error', stderr.getvalue())

    def test_traza_truncada_a_8000(self):
        db = DbFalsa()
        error = ValueError('x' * 20000)
        Ejecucion(db, 't').registrar('upsert', error)
        data = db.sentencias[0][1]
        self.assertEqual(len(data[9]), 8000)
        self.assertEqual(len(data[8]), 8000)

    def test_fallo_al_insertar_no_se_propaga_y_va_a_stderr(self):
        db = DbFalsa(falla=True)
        ej = Ejecucion(db, 't')
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            ej.registrar('upsert', ValueError('dato raro de BDNS'), codigo_bdns='1')
        salida = stderr.getvalue()
        self.assertIn('dato raro de BDNS', salida)
        self.assertIn('base de datos caída', salida)
        self.assertEqual(ej.errores, 1)

    def test_contador_y_resumen(self):
        ej = Ejecucion(DbFalsa(), 'convocatoriasFecha')
        ej.registrar('descarga', 'BDNS respondió 500', tipo_error='HTTP 500')
        ej.registrar('upsert', ValueError('x'))
        self.assertEqual(ej.errores, 2)
        self.assertEqual(ej.resumen(), f'ejecución {ej.id}: 2 errores registrados')

    def test_cada_ejecucion_tiene_su_id(self):
        self.assertNotEqual(Ejecucion(DbFalsa(), 't').id, Ejecucion(DbFalsa(), 't').id)


class CerrarTest(unittest.TestCase):
    def test_resuelto_solo_toca_etapas_reprocesables_pendientes(self):
        db = DbFalsa(devolver=[(1,), (2,)])
        ej = Ejecucion(db, 'reprocesarErrores')
        self.assertEqual(ej.cerrar_pendientes(['123456', 777], 'resuelto'), 2)

        sql, data = db.sentencias[0]
        self.assertIn("e.estado = 'pendiente'", sql)
        self.assertIn('e.codigo_bdns = ANY(%s)', sql)
        estado, ejecucion_id, codigos, etapas = data
        self.assertEqual((estado, ejecucion_id, codigos), ('resuelto', ej.id, ['123456', '777']))
        self.assertEqual(sorted(etapas), ['anuncio', 'descarga', 'embedding', 'scoring', 'upsert'])
        for etapa in ('documento', 'listado', 'cierre', 'historial_v9'):
            self.assertNotIn(etapa, etapas)

    def test_descartado_incluye_documento(self):
        db = DbFalsa(devolver=[])
        Ejecucion(db, 't').cerrar_pendientes(['123456'], 'descartado')
        etapas = db.sentencias[0][1][3]
        self.assertIn('documento', etapas)
        for etapa in ('listado', 'cierre', 'historial_v9'):
            self.assertNotIn(etapa, etapas)

    def test_listas_vacias_no_lanzan_sentencia(self):
        db = DbFalsa(devolver=[(1,)])
        ej = Ejecucion(db, 't')
        self.assertEqual(ej.cerrar_pendientes([], 'resuelto'), 0)
        self.assertEqual(ej.descartar_documentos_borrados([]), 0)
        self.assertEqual(db.sentencias, [])

    def test_descartar_documentos_borrados(self):
        db = DbFalsa(devolver=[(7,)])
        ej = Ejecucion(db, 't')
        self.assertEqual(ej.descartar_documentos_borrados([42, 43]), 1)
        sql, data = db.sentencias[0]
        self.assertIn("e.etapa = 'documento'", sql)
        self.assertIn('NOT EXISTS (SELECT 1 FROM documentos d WHERE d.id = e.documento_id)', sql)
        self.assertIn("e.estado = 'pendiente'", sql)
        self.assertIn('e.convocatoria_id = ANY(%s)', sql)
        self.assertEqual(data, ('descartado', ej.id, [42, 43]))

        ej.descartar_documentos_borrados()
        sql, data = db.sentencias[1]
        self.assertNotIn('convocatoria_id', sql)
        self.assertEqual(data, ('descartado', ej.id))

    def test_cerrar_documento_e_historial(self):
        db = DbFalsa(devolver=None)
        ej = Ejecucion(db, 't')
        self.assertEqual(ej.cerrar_documento(555), 0)
        self.assertEqual(ej.cerrar_historial(99), 0)
        (sql_doc, data_doc), (sql_his, data_his) = db.sentencias
        self.assertIn("e.etapa = 'documento'", sql_doc)
        self.assertEqual(data_doc, ('resuelto', ej.id, 555))
        self.assertIn("e.etapa = 'historial_v9'", sql_his)
        self.assertEqual(data_his, ('resuelto', ej.id, 99))

    def test_fallo_al_cerrar_no_se_propaga(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(Ejecucion(DbFalsa(falla=True), 't').cerrar_pendientes(['1'], 'resuelto'), 0)
        self.assertIn('base de datos caída', stderr.getvalue())

    def test_resolver_bloques(self):
        db = DbFalsa(devolver=[(1,)])
        ej = Ejecucion(db, 'clasificarBloques')
        self.assertEqual(ej.resolver_bloques(), 2)
        (sql_res, data_res), (sql_desc, data_desc) = db.sentencias
        for sql in (sql_res, sql_desc):
            self.assertIn("e.etapa = 'bloque'", sql)
            self.assertIn("(e.contexto->>'chunk_id')::bigint", sql)
        self.assertIn('dc.bloque IS NOT NULL', sql_res)
        self.assertEqual(data_res, ('resuelto', ej.id))
        self.assertIn('NOT EXISTS', sql_desc)
        self.assertEqual(data_desc, ('descartado', ej.id))

    def test_resolver_resumenes(self):
        db = DbFalsa(devolver=[(1,), (2,)])
        ej = Ejecucion(db, 'resumirConvocatorias')
        self.assertEqual(ej.resolver_resumenes("md5(c.descripcion)"), 2)
        (sql, data), = db.sentencias
        self.assertIn("e.estado = 'pendiente'", sql)
        self.assertIn("e.etapa = 'resumen'", sql)
        self.assertIn('c.titulo IS NOT NULL', sql)
        # una resumida con la huella desfasada (pendiente de rehacer) sigue pendiente
        self.assertIn('c.resumen_huella = md5(c.descripcion)', sql)
        self.assertEqual(data, ('resuelto', ej.id))

    def test_resolver_objetivos(self):
        db = DbFalsa(devolver=[(1,)])
        ej = Ejecucion(db, 'resumirConvocatorias')
        self.assertEqual(ej.resolver_objetivos(('objeto', 'cuantia')), 1)
        (sql, data), = db.sentencias
        self.assertIn("e.etapa = 'objetivo'", sql)
        self.assertIn("c.objetivo_origen = 'bases'", sql)
        self.assertIn('dc.bloque = ANY(%s)', sql)
        self.assertEqual(data, ('resuelto', ej.id, ['objeto', 'cuantia']))

    def test_resolver_procedimientos(self):
        db = DbFalsa(devolver=[(1,), (2,), (3,)])
        ej = Ejecucion(db, 'sugerirProcedimiento')
        self.assertEqual(ej.resolver_procedimientos(), 3)
        (sql, data), = db.sentencias
        self.assertIn("e.estado = 'pendiente'", sql)
        self.assertIn("e.etapa = 'procedimiento'", sql)
        # una sugerencia anterior al error (reclasificación fallida) no lo cierra
        self.assertIn('p.updated_at > e.created_at', sql)
        self.assertEqual(data, ('resuelto', ej.id))

    def test_procedimiento_no_es_reprocesable(self):
        # reprocesarErrores.py selecciona solo ETAPAS_REPROCESABLES (y 'documento')
        self.assertNotIn('procedimiento', registro_errores.ETAPAS_REPROCESABLES)

    def test_resumen_no_es_reprocesable(self):
        self.assertNotIn('resumen', registro_errores.ETAPAS_REPROCESABLES)

    def test_tope_de_documento(self):
        self.assertEqual(registro_errores.MAX_INTENTOS_DOCUMENTO, 3)


if __name__ == '__main__':
    unittest.main()
