"""Procesamiento por lotes de datBBDD (procesar_convocatorias / procesar_lote
y el helper _fase). BDNS y la base de datos se simulan; el registro de
errores es el real (Ejecucion), así que sus INSERT y cierres se cuentan en
la base de datos falsa. El scoring es el real (puro) y el modelo de
embeddings es falso."""
import contextlib
import io
import unittest
from unittest import mock

import numpy as np

from keywords import datBBDD
from keywords.registro_errores import Ejecucion


def _normalizar(sql):
    return ' '.join(sql.split())


ORGANO = (1, 'ESTADO', 'MINISTERIO', 'DG', 55)       # ya existe y resuelto
CATALOGOS = [('sector', 'C', 3)]


class DbFalsa:
    def __init__(self, existentes=(), falla_upsert=()):
        self.sentencias = []               # (sql normalizado, data o filas)
        self.existentes = set(existentes)  # codigo_bdns ya guardados
        self.falla_upsert = set(falla_upsert)
        self.guardadas = set()             # ids con UPSERT hecho

    def query(self, sql, data=None):
        s = _normalizar(sql)
        self.sentencias.append((s, data))
        if 'FROM organos ORDER BY id' in s:
            return [ORGANO]
        if s.startswith('SELECT tipo, codigo, id FROM catalogo_items'):
            return list(CATALOGOS)
        if s.startswith('SELECT codigo_bdns FROM convocatorias'):
            return [(c,) for c in data[0] if c in self.existentes]
        if s.startswith('SELECT 1 FROM convocatorias'):
            return [(1,)] if data[0] in self.guardadas else []
        if s.startswith('UPDATE errores_procesamiento'):
            return []
        if s.startswith('SELECT'):
            return []
        return None

    def ejecutar_lote(self, sql, filas, template=None):
        filas = list(filas)
        if not filas:
            return None
        s = _normalizar(sql)
        self.sentencias.append((s, filas))
        if s.startswith('INSERT INTO convocatorias'):
            if self.falla_upsert & {f[0] for f in filas}:
                raise ValueError('valor fuera de rango')
            self.guardadas |= {f[0] for f in filas}
        return None

    # ── consultas sobre lo ejecutado ──
    def lotes(self, prefijo):
        return [d for s, d in self.sentencias if s.startswith(prefijo)]

    def ids_en(self, prefijo):
        return [f[0] for filas in self.lotes(prefijo) for f in filas]

    def errores(self):
        """(etapa, codigo_bdns, convocatoria_id) de cada error registrado."""
        return [(d[2], d[3], d[4]) for s, d in self.sentencias
                if s.startswith('INSERT INTO errores_procesamiento')]

    def cierres(self, estado):
        return [d[2] for s, d in self.sentencias
                if s.startswith('UPDATE errores_procesamiento') and d[0] == estado
                and 'codigo_bdns = ANY' in s]


def conv_id(codigo):
    return 1000 + int(codigo)


def detalle(codigo):
    return {
        'id': conv_id(codigo), 'codigoBDNS': codigo, 'numeroConvocatoria': codigo,
        'fechaRecepcion': '2026-01-10', 'descripcion': f'Ayudas a pymes {codigo}',
        'tipoConvocatoria': 'Concurrencia competitiva - canónica',
        'organo': {'nivel1': 'ESTADO', 'nivel2': 'MINISTERIO', 'nivel3': 'DG'},
        'sectores': [{'codigo': 'C', 'descripcion': 'INDUSTRIA'}],
        'documentos': [{'id': 1, 'nombreFic': 'bases.pdf'}],
    }


class ModeloFalso:
    def __init__(self, falla_con=None):
        self.falla_con = falla_con
        self.llamadas = 0

    def encode(self, textos, normalize_embeddings):
        self.llamadas += 1
        if self.falla_con and any(self.falla_con in t for t in textos):
            raise RuntimeError('texto que rompe el modelo')
        return np.ones((len(textos), 4)) / 2


def codigos(n, desde=1):
    return [str(i) for i in range(desde, desde + n)]


class LotesTest(unittest.TestCase):
    def setUp(self):
        datBBDD.reiniciar_cache()
        self.addCleanup(datBBDD.reiniciar_cache)
        self.estados = {}               # codigo -> status HTTP distinto de 200
        self.pedidos = []
        self.get = mock.patch.object(datBBDD.requests, 'get', side_effect=self._get).start()
        self.modelo = ModeloFalso()
        mock.patch.object(datBBDD._embedder, '_get_model', return_value=self.modelo).start()
        self.addCleanup(mock.patch.stopall)

    def _get(self, url, params, timeout):
        codigo = params['numConv']
        self.pedidos.append(codigo)
        r = mock.Mock(status_code=self.estados.get(codigo, 200))
        r.json.return_value = detalle(codigo)
        return r

    def procesar(self, cods, db, tipe='Fechas', **kwargs):
        ejecucion = Ejecucion(db, 'test')
        with contextlib.redirect_stdout(io.StringIO()) as salida:
            resultados = datBBDD.procesar_convocatorias(cods, db, tipe, ejecucion, **kwargs)
        self.salida = salida.getvalue()
        return resultados

    def test_120_codigos_en_3_lotes(self):
        db = DbFalsa()
        resultados = self.procesar(codigos(120), db)
        self.assertEqual([len(f) for f in db.lotes('INSERT INTO convocatorias')], [50, 50, 20])
        self.assertEqual(set(resultados.values()), {'ok'})
        self.assertEqual(len(resultados), 120)
        self.assertEqual(len(db.ids_en('WITH v (convocatoria_id')), 120)        # scoring
        self.assertEqual(len(db.ids_en('UPDATE convocatorias c SET embedding')), 120)
        self.assertEqual(db.errores(), [])
        self.assertEqual(self.modelo.llamadas, 3)
        self.assertNotIn('fallback', self.salida)

    def test_sentencias_de_un_lote_de_50_igual_que_de_5(self):
        cuentas = []
        for n in (5, 50):
            datBBDD.reiniciar_cache()
            db = DbFalsa()
            self.procesar(codigos(n), db)
            cuentas.append(len(db.sentencias))
        self.assertEqual(cuentas[0], cuentas[1])
        # 3 cargas de la caché + upsert + 2 documentos + scoring + embedding
        # + descartar documentos borrados + resuelto.
        self.assertEqual(cuentas[1], 10)

    def test_falla_el_upsert_de_la_numero_10(self):
        db = DbFalsa(falla_upsert={conv_id('10')})
        resultados = self.procesar(codigos(50), db)

        self.assertEqual(db.errores(), [('upsert', '10', None)])   # fila nueva: sin FK rota
        self.assertEqual(resultados['10'], 'error')
        self.assertEqual(sum(r == 'ok' for r in resultados.values()), 49)
        self.assertEqual(len(db.guardadas), 49)
        for prefijo in ('WITH v (convocatoria_id', 'UPDATE convocatorias c SET embedding'):
            ids = db.ids_en(prefijo)
            self.assertEqual(len(ids), 49)
            self.assertNotIn(conv_id('10'), ids)
        self.assertIn('[lote] fase upsert: fallback a 50 convocatorias', self.salida)
        self.assertNotIn('10', db.cierres('resuelto')[0])

    def test_falla_el_upsert_de_una_existente_guarda_su_id(self):
        db = DbFalsa(falla_upsert={conv_id('3')})
        db.guardadas.add(conv_id('3'))
        self.procesar(codigos(5), db)
        self.assertEqual(db.errores(), [('upsert', '3', conv_id('3'))])

    def test_falla_el_scoring_de_una(self):
        db = DbFalsa()
        real = datBBDD._scorer.calcular_resultado

        def calcular(dat, pesos, umbrales):
            if dat['codigoBDNS'] == '7':
                raise ZeroDivisionError('pesos a cero')
            return real(dat, pesos, umbrales)

        with mock.patch.object(datBBDD._scorer, 'calcular_resultado', side_effect=calcular):
            resultados = self.procesar(codigos(20), db)

        self.assertEqual(db.errores(), [('scoring', '7', conv_id('7'))])
        self.assertEqual(resultados['7'], 'error')
        self.assertIn(conv_id('7'), db.guardadas)
        self.assertIn(conv_id('7'), db.ids_en('UPDATE convocatorias c SET embedding'))
        self.assertEqual(len(db.ids_en('WITH v (convocatoria_id')), 19)
        # Los documentos borrados se descartan también para la del scoring fallido.
        descartes = [d for s, d in db.sentencias if 'NOT EXISTS (SELECT 1 FROM documentos' in s]
        self.assertIn(conv_id('7'), descartes[0][2])

    def test_falla_el_embedding_de_una(self):
        self.modelo.falla_con = 'pymes 4'
        db = DbFalsa()
        resultados = self.procesar(codigos(10), db)
        self.assertEqual(db.errores(), [('embedding', '4', conv_id('4'))])
        self.assertEqual(resultados['4'], 'error')
        self.assertEqual(sorted(db.ids_en('UPDATE convocatorias c SET embedding')),
                         sorted(conv_id(c) for c in codigos(10) if c != '4'))
        self.assertEqual(len(db.ids_en('WITH v (convocatoria_id')), 10)

    def test_dos_500_son_errores_de_descarga(self):
        self.estados = {'5': 500, '20': 500}
        db = DbFalsa()
        resultados = self.procesar(codigos(50), db)
        self.assertEqual(sorted(db.errores()), [('descarga', '20', None), ('descarga', '5', None)])
        self.assertEqual(len(db.guardadas), 48)
        self.assertEqual((resultados['5'], resultados['20']), ('error', 'error'))

    def test_204_y_no_canonica_se_descartan_juntas(self):
        self.estados = {'2': 204}
        db = DbFalsa()
        with mock.patch.object(datBBDD, 'TIPOS_CANONICOS', ('Concurrencia competitiva - canónica',)):
            original = self._get

            def get(url, params, timeout):
                r = original(url, params, timeout)
                if params['numConv'] == '3':
                    r.json.return_value = {**detalle('3'), 'tipoConvocatoria': 'Instrumental'}
                return r
            self.get.side_effect = get
            resultados = self.procesar(codigos(4), db)
        self.assertEqual((resultados['2'], resultados['3']), ('no_existe', 'no_canonica'))
        self.assertEqual(db.cierres('descartado'), [['2', '3']])
        self.assertEqual(db.cierres('resuelto'), [['1', '4']])
        self.assertEqual(db.errores(), [])

    def test_recientes_solo_pide_las_nuevas(self):
        todos = codigos(100)
        db = DbFalsa(existentes=todos[:90])
        resultados = self.procesar(todos, db, tipe='Recientes')
        self.assertEqual(self.pedidos, todos[90:])
        self.assertEqual(set(resultados.values()), {'ok'})
        self.assertEqual(sorted(db.guardadas), [conv_id(c) for c in todos[90:]])
        filtros = db.lotes('SELECT codigo_bdns FROM convocatorias')
        self.assertEqual(len(filtros), 2)               # una consulta por lote
        resueltos = [c for lote in db.cierres('resuelto') for c in lote]
        self.assertEqual(resueltos, todos[90:])         # las existentes no se tocan

    def test_otros_modos_no_filtran(self):
        db = DbFalsa(existentes=codigos(3))
        self.procesar(codigos(3), db, tipe='Reproceso')
        self.assertEqual(self.pedidos, codigos(3))
        self.assertEqual(db.lotes('SELECT codigo_bdns FROM convocatorias'), [])

    def test_codigos_repetidos_una_sola_peticion(self):
        db = DbFalsa()
        resultados = self.procesar(['1', '2', '1', 2, '3', '2'], db)
        self.assertEqual(self.pedidos, ['1', '2', '3'])
        self.assertEqual(list(resultados), ['1', '2', '3'])

    def test_pausa_entre_peticiones_y_nunca_antes_de_la_primera(self):
        eventos = []
        self.get.side_effect = lambda **kw: (eventos.append('get'), self._get(**kw))[1]
        db = DbFalsa()
        self.procesar(codigos(5), db, pausa=0.5, dormir=lambda s: eventos.append(s), tam_lote=2)
        self.assertEqual(eventos, ['get', 0.5, 'get', 0.5, 'get', 0.5, 'get', 0.5, 'get'])

    def test_sin_pausa_no_duerme(self):
        dormir = mock.Mock()
        self.procesar(codigos(3), DbFalsa(), dormir=dormir)
        dormir.assert_not_called()

    def test_peticiones_con_cinco_intentos_y_timeout(self):
        self.get.side_effect = ConnectionError('sin red')
        db = DbFalsa()
        resultados = self.procesar(['1'], db)
        self.assertEqual(self.get.call_count, 5)
        self.assertEqual(self.get.call_args.kwargs['timeout'], 60)
        self.assertEqual(resultados, {'1': 'error'})
        self.assertEqual(db.errores(), [('descarga', '1', None)])

    def test_mismo_contenido_en_lote_que_solo(self):
        db_lote, db_solo = DbFalsa(), DbFalsa()
        self.procesar(codigos(5), db_lote)
        datBBDD.reiniciar_cache()
        self.procesar(['3'], db_solo)
        for prefijo in ('INSERT INTO convocatorias', 'INSERT INTO documentos',
                        'DELETE FROM documentos', 'WITH v (convocatoria_id'):
            fila_lote = [f for f in db_lote.lotes(prefijo)[0] if f[0] == conv_id('3')]
            self.assertEqual(fila_lote, db_solo.lotes(prefijo)[0], prefijo)


class FaseTest(unittest.TestCase):
    class Item:
        def __init__(self, n):
            self.codigo, self.id = str(n), 100 + n

    def setUp(self):
        self.ejecucion = mock.Mock()
        self.items = [self.Item(n) for n in range(1, 6)]

    def fase(self, items, fn, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as salida:
            pasan = datBBDD._fase('scoring', items, fn, self.ejecucion, **kwargs)
        return pasan, salida.getvalue()

    def test_lote_correcto_una_llamada(self):
        fn = mock.Mock()
        pasan, salida = self.fase(self.items, fn)
        fn.assert_called_once_with(self.items)
        self.assertEqual(pasan, self.items)
        self.ejecucion.registrar.assert_not_called()
        self.assertEqual(salida, '')

    def test_un_item_malo_en_cinco(self):
        error = ValueError('malo')

        def fn(xs):
            if any(x.codigo == '3' for x in xs):
                raise error
        fn = mock.Mock(side_effect=fn)
        pasan, salida = self.fase(self.items, fn, nombre='prueba')

        self.assertEqual(fn.call_count, 6)
        self.assertEqual([x.codigo for x in pasan], ['1', '2', '4', '5'])
        self.ejecucion.registrar.assert_called_once_with('scoring', error, codigo_bdns='3',
                                                         convocatoria_id=103)
        self.assertIn('[lote] fase prueba: fallback a 5 convocatorias', salida)

    def test_lote_de_uno_que_falla_sin_reintento(self):
        fn = mock.Mock(side_effect=RuntimeError('x'))
        pasan, salida = self.fase(self.items[:1], fn, conv_id=lambda x: None)
        self.assertEqual(fn.call_count, 1)
        self.assertEqual(pasan, [])
        self.assertEqual(self.ejecucion.registrar.call_args.kwargs,
                         {'codigo_bdns': '1', 'convocatoria_id': None})
        self.assertEqual(salida, '')

    def test_lista_vacia(self):
        fn = mock.Mock()
        self.assertEqual(self.fase([], fn)[0], [])
        fn.assert_not_called()


class FilaUpsertTest(unittest.TestCase):
    """La fila del UPSERT lleva el origen de cada fecha junto a su columna."""

    def fila(self, **fechas):
        dat = {'id': 7, 'codigoBDNS': 940001, 'descripcion': 'Ayudas', 'fechaRecepcion': '2026-11-11',
               'organo': {'nivel1': 'ESTADO', 'nivel2': 'MINISTERIO', 'nivel3': 'DG'},
               'textFin': '15 días hábiles', 'textInicio': None, **fechas}
        with mock.patch.object(datBBDD, 'buscar_organo_id', return_value=1), \
                mock.patch.object(datBBDD, 'buscar_o_insertar_catalogo', return_value=None):
            fila = datBBDD._fila_upsert(dat, db=None)
        columnas = [c.strip() for c in datBBDD._SQL_UPSERT.split('(', 1)[1].split(')', 1)[0].split(',')]
        self.assertEqual(len(fila) + 2, len(columnas))       # procesada y fuente van fijas en la plantilla
        self.assertEqual(datBBDD._PLANTILLA_UPSERT.count('%s'), len(fila))
        return dict(zip(columnas, fila))

    def test_fin_calculado_e_inicio_de_bdns(self):
        f = self.fila(fechaInicioSolicitud='2026-11-20')
        self.assertEqual((f['fecha_inicio_origen'], f['fecha_fin_origen']), ('bdns', 'calculada'))
        self.assertEqual(f['fecha_fin_solicitud'].date().isoformat(), '2026-12-11')

    def test_sin_fechas(self):
        f = self.fila(textFin='NO PROCEDE')
        self.assertEqual((f['fecha_inicio_solicitud'], f['fecha_inicio_origen'],
                          f['fecha_fin_solicitud'], f['fecha_fin_origen']), (None, None, None, None))
        self.assertIn('fecha_fin_origen       = EXCLUDED.fecha_fin_origen', datBBDD._SQL_UPSERT)


if __name__ == '__main__':
    unittest.main()
