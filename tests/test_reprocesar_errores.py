"""reprocesarErrores.py con base de datos falsa y procesar_convocatorias
simulado (salvo PausaTest, que usa el real con BDNS simulado). La semántica de las consultas (tope, documentos agotados) se
comprueba por su estructura y sus parámetros."""
import contextlib
import io
import unittest
from unittest import mock

import reprocesarErrores as rp


class DbFalsa:
    def __init__(self, codigos=(), omitidas=0):
        self.sentencias = []
        self.codigos = list(codigos)
        self.omitidas = omitidas

    def query(self, sql, data=None):
        self.sentencias.append((sql, data))
        if 'SELECT codigo_bdns, min(created_at)' in sql:
            return [{'codigo_bdns': c} for c in self.codigos]
        if 'SELECT count(*) FROM agotadas' in sql:
            return [(self.omitidas,)]
        if 'SELECT count(*)' in sql:
            return [(0,)]
        return []

    def escrituras(self):
        return [s for s, _ in self.sentencias if s.lstrip().startswith(('UPDATE', 'INSERT', 'DELETE'))]


def reprocesar(db, resultados=None, **kwargs):
    """`resultados`: el de cada código seleccionado, en orden."""
    por_codigo = dict(zip(db.codigos, resultados or []))
    with mock.patch.object(rp.datBBDD, 'procesar_convocatorias',
                           return_value=por_codigo) as procesar, \
         contextlib.redirect_stdout(io.StringIO()):
        contadores = rp.reprocesar(db, dormir=lambda s: None, **kwargs)
    return contadores, procesar


class SeleccionTest(unittest.TestCase):
    def test_tope_por_defecto_y_codigo_lo_ignora(self):
        normal = rp.parametros_seleccion()
        self.assertEqual(normal['max_intentos'], 3)
        self.assertIsNone(normal['codigo'])
        self.assertEqual(normal['limite'], 200)
        self.assertEqual(normal['tarea'], 'reprocesarErrores')

        con_codigo = rp.parametros_seleccion(codigo=123456, max_intentos=3)
        self.assertIsNone(con_codigo['max_intentos'])
        self.assertEqual(con_codigo['codigo'], '123456')

    def test_la_consulta_aplica_el_tope_del_propio_reproceso(self):
        sql = rp._SQL_SELECCION
        self.assertIn("count(*) FILTER (WHERE tarea = %(tarea)s) >= %(max_intentos)s::int", sql)
        self.assertIn('%(max_intentos)s::int IS NOT NULL', sql)        # NULL con --codigo
        self.assertIn('NOT IN (SELECT codigo_bdns FROM agotadas)', sql)
        self.assertIn("estado = 'pendiente'", sql)
        self.assertIn('ORDER BY primer_error', sql)
        self.assertEqual(sorted(rp.parametros_seleccion()['etapas']),
                         ['anuncio', 'descarga', 'embedding', 'scoring', 'upsert'])

    def test_documentos_por_debajo_del_tope_si_agotados_no(self):
        sql = rp._SQL_SELECCION
        self.assertIn("HAVING count(*) < %(max_doc)s", sql)
        self.assertIn("etapa = 'documento' AND documento_id IN (SELECT documento_id FROM docs_vivos)",
                      sql)
        self.assertEqual(rp.parametros_seleccion()['max_doc'], 3)


class ReprocesarTest(unittest.TestCase):
    def test_dry_run_no_llama_a_bdns_ni_escribe(self):
        db = DbFalsa(codigos=['1', '2'], omitidas=1)
        contadores, consultar = reprocesar(db, dry_run=True)
        consultar.assert_not_called()
        self.assertEqual(db.escrituras(), [])
        self.assertEqual(contadores['omitidas'], 1)

    def test_limpieza_inicial_sin_dry_run(self):
        db = DbFalsa()
        reprocesar(db)
        escrituras = db.escrituras()
        self.assertEqual(len(escrituras), 2)
        self.assertIn('NOT EXISTS (SELECT 1 FROM documentos', escrituras[0])
        self.assertIn('documento_chunks', escrituras[1])

    def test_contadores_del_resumen(self):
        db = DbFalsa(codigos=['1', '2', '3', '4', '5'], omitidas=2)
        contadores, procesar = reprocesar(
            db, resultados=['ok', 'error', 'no_existe', 'no_canonica', 'ok'])

        procesar.assert_called_once()
        self.assertEqual(procesar.call_args.args[0], ['1', '2', '3', '4', '5'])
        self.assertEqual(procesar.call_args.args[2], 'Reproceso')
        self.assertEqual(procesar.call_args.kwargs['pausa'], 0.5)
        self.assertEqual(
            {k: contadores[k] for k in ('reprocesadas', 'ok', 'error', 'no_existe',
                                        'no_canonica', 'omitidas')},
            {'reprocesadas': 5, 'ok': 2, 'error': 1, 'no_existe': 1, 'no_canonica': 1,
             'omitidas': 2})

    def test_codigo_y_limite_llegan_a_la_consulta(self):
        db = DbFalsa()
        reprocesar(db, codigo='777', limite=5)
        (_, params), = [(s, d) for s, d in db.sentencias if 'min(created_at)' in s]
        self.assertEqual((params['codigo'], params['limite'], params['max_intentos']),
                         ('777', 5, None))


class PausaTest(unittest.TestCase):
    """procesar_convocatorias real: 0,5 s entre cada dos peticiones a BDNS."""

    def test_medio_segundo_entre_peticiones(self):
        eventos = []

        def get(url, params, timeout):
            eventos.append(('get', params['numConv']))
            return mock.Mock(status_code=204)            # no_existe: nada que guardar

        db = DbFalsa(codigos=['1', '2', '3'])
        with mock.patch.object(rp.datBBDD.requests, 'get', side_effect=get), \
             contextlib.redirect_stdout(io.StringIO()):
            contadores = rp.reprocesar(db, dormir=lambda s: eventos.append(('dormir', s)))

        self.assertEqual(eventos, [('get', '1'), ('dormir', 0.5), ('get', '2'),
                                   ('dormir', 0.5), ('get', '3')])
        self.assertEqual(contadores['no_existe'], 3)


class AyudaTest(unittest.TestCase):
    def test_opciones(self):
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida), self.assertRaises(SystemExit):
            rp.main(['--help'])
        for opcion in ('--codigo', '--limite', '--max-intentos', '--dry-run'):
            self.assertIn(opcion, salida.getvalue())


if __name__ == '__main__':
    unittest.main()
