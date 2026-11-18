"""scripts/recalcular_plazos.py sin base de datos: conexión falsa."""
import contextlib
import csv
import io
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "scripts"))

import recalcular_plazos as rp  # noqa: E402

AHORA = datetime(2026, 11, 13)
# Analizador anterior falso: por defecto, el actual (lo que salía = lo que sale).
ANTERIOR = rp.resolver_fechas


def fila(i=1, text_fin='Quince días hábiles desde el día siguiente a la publicación del extracto en el BOPZ',
         fin=date(2026, 11, 12), inicio=None, estado='Cerrada', text_inicio=None, recepcion=date(2026, 11, 11),
         inicio_origen=None, fin_origen=None):
    return dict(id=i, codigo_bdns=str(940000 + i), descripcion='Ayudas', fecha_recepcion=recepcion,
                fecha_inicio_solicitud=inicio, fecha_fin_solicitud=fin, fecha_inicio_origen=inicio_origen,
                fecha_fin_origen=fin_origen, text_inicio=text_inicio, text_fin=text_fin,
                abierto_indefinido=False, estado_vigencia=estado)


def anterior_con(fecha_fin=None, fecha_inicio=None):
    """Analizador anterior falso que devolvía estas fechas."""
    def resolver(dat, recepcion, ahora=None):
        return {'fechaInicio': fecha_inicio and datetime.combine(fecha_inicio, datetime.min.time()),
                'fechaFin': fecha_fin and datetime.combine(fecha_fin, datetime.min.time())}
    return resolver


class OrigenTest(unittest.TestCase):
    """Requisito «Recálculo…»: origen de las fechas ya guardadas (design.md, D6)."""

    def test_fecha_de_bdns_ya_guardada(self):
        f = fila(fin=date(2026, 12, 15), text_fin='15 días hábiles desde la publicación', estado='Abierta')
        n = rp.recalcular(f, AHORA, anterior_con(date(2026, 12, 2)))
        self.assertEqual((n.fin, n.fin_origen, n.candidata), (date(2026, 12, 15), 'bdns', False))

    def test_inicio_calculado_ya_guardado(self):
        f = fila(inicio=date(2026, 11, 12), text_inicio='Día siguiente a la publicación',
                 fin=date(2026, 12, 15), text_fin='Hasta el 15/12/2026', estado='Abierta')
        n = rp.recalcular(f, AHORA, ANTERIOR)
        self.assertEqual((n.inicio, n.inicio_origen, n.fin, n.fin_origen),
                         (date(2026, 11, 12), 'calculada', date(2026, 12, 15), 'texto'))

    def test_calculada_por_el_analizador_anterior(self):
        # El actual saca otra fecha; la guardada es la que sacaba el anterior.
        f = fila(fin=date(2026, 11, 30), text_fin='Un mes desde la publicación', estado='Abierta')
        n = rp.recalcular(f, AHORA, anterior_con(date(2026, 11, 30)))
        self.assertEqual((n.fin, n.fin_origen), (date(2026, 11, 30), 'calculada'))

    def test_fin_de_bdns_igual_a_recepcion_mas_uno_no_se_toca(self):
        # El anterior calculaba otra cosa: el recepción + 1 guardado venía de BDNS.
        n = rp.recalcular(fila(), AHORA, anterior_con(date(2026, 12, 2)))
        self.assertEqual((n.fin, n.fin_origen, n.estado, n.candidata), (date(2026, 11, 12), 'bdns', 'Cerrada', False))

    def test_inicio_de_bdns_es_la_base_del_fin(self):
        f = fila(inicio=date(2026, 11, 20), fin=date(2026, 12, 11), text_fin='15 días hábiles', estado='Pendiente')
        n = rp.recalcular(f, AHORA, anterior_con())
        self.assertEqual((n.inicio_origen, n.fin_origen), ('bdns', 'calculada'))

    def test_origen_ya_guardado_se_respeta(self):
        f = fila(fin=date(2026, 12, 2), fin_origen='bdns', text_fin='15 días hábiles desde la publicación')
        self.assertEqual(rp.recalcular(f, AHORA, ANTERIOR).fin_origen, 'bdns')


class CandidataTest(unittest.TestCase):
    def test_fin_nulo_entra_siempre(self):
        self.assertTrue(rp.es_candidata(fila(fin=None, text_fin='Hasta el 31/12/2026 o hasta agotar el presupuesto'),
                                        None))

    def test_recepcion_mas_uno_solo_con_duracion(self):
        self.assertTrue(rp.es_candidata(fila(), 'calculada'))
        self.assertFalse(rp.es_candidata(fila(text_fin='A partir del día siguiente al de la publicación'),
                                         'calculada'))

    def test_fin_de_bdns_nunca(self):
        self.assertFalse(rp.es_candidata(fila(), 'bdns'))

    def test_sin_texto_nunca(self):
        self.assertFalse(rp.es_candidata(fila(fin=None, text_fin='  '), None))


class RecalcularTest(unittest.TestCase):
    def test_cerrada_por_el_fallo_se_reabre(self):
        n = rp.recalcular(fila(), AHORA, anterior_con(date(2026, 11, 12)))
        self.assertEqual(n, rp.Nuevo(None, date(2026, 12, 2), 'Abierta', None, 'calculada', True))

    def test_sin_fecha_de_fin_y_con_el_inicio_guardado(self):
        with mock.patch.object(rp, 'resolver_fechas', wraps=rp.resolver_fechas) as rf:
            n = rp.recalcular(fila(inicio=date(2026, 11, 20), fin=None, text_fin='15 días hábiles'), AHORA,
                              anterior_con())
        dat = rf.call_args.args[0]
        self.assertIsNone(dat['fechaFinSolicitud'])
        self.assertEqual(dat['fechaInicioSolicitud'], '2026-11-20')
        self.assertEqual((n.inicio_origen, n.fin, n.fin_origen), ('bdns', date(2026, 12, 11), 'calculada'))

    def test_inicio_vacio_se_reestima(self):
        n = rp.recalcular(fila(fin=None, text_fin='15 días hábiles',
                               text_inicio='Día siguiente a la publicación en el DOE'), AHORA, ANTERIOR)
        self.assertEqual((n.inicio, n.inicio_origen, n.fin), (date(2026, 11, 12), 'calculada', date(2026, 12, 3)))


class ProcesarTest(unittest.TestCase):
    def test_marca_lo_que_cambia_y_sigue_tras_un_fallo(self):
        sin_cambio = fila(2, text_fin='SIN PLAZO DE SOLICITUD', fin=None, estado='SinDatos')
        rota = fila(3, fin=None)
        rota['fecha_recepcion'] = 'no es una fecha'
        solo_origen = fila(4, fin=date(2026, 12, 15), estado='Abierta')
        registrados = []
        res = rp.procesar([fila(1), sin_cambio, rota, solo_origen], AHORA, anterior_con(date(2026, 11, 12)),
                          lambda e, f: registrados.append(f['id']))
        self.assertEqual([(f['id'], cambia) for f, _, cambia in res], [(1, True), (2, False), (4, True)])
        self.assertEqual(res[2][1].fin_origen, 'bdns')
        self.assertEqual(registrados, [3])
        self.assertEqual(rp.transiciones(res), {'Cerrada -> Abierta': 1})

    def test_segunda_pasada_no_cambia_nada(self):
        filas = [fila(1), fila(2, fin=date(2026, 12, 15), estado='Abierta'),
                 fila(3, fin=None, text_fin='15 Dies Hàbils', estado='SinDatos')]
        anterior = anterior_con(date(2026, 11, 12))
        primera = rp.procesar(filas, AHORA, anterior, None)
        aplicadas = [dict(f, fecha_inicio_solicitud=n.inicio, fecha_fin_solicitud=n.fin, estado_vigencia=n.estado,
                          fecha_inicio_origen=n.inicio_origen, fecha_fin_origen=n.fin_origen)
                     for f, n, _ in primera]
        self.assertEqual([c for _, _, c in rp.procesar(aplicadas, AHORA, anterior, None)], [False] * 3)


class ConnFalsa:
    def __init__(self, filas=(), rowcount=0):
        self.filas, self.commits, self.rollbacks, self.readonly = list(filas), 0, 0, None
        self.cur = mock.MagicMock()
        self.cur.__enter__.return_value.fetchall.return_value = self.filas
        self.cur.__enter__.return_value.rowcount = rowcount

    def set_session(self, readonly):
        self.readonly = readonly

    def cursor(self, **kw):
        return self.cur

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass


class AplicarTest(unittest.TestCase):
    def test_update_con_guarda_y_commit_por_lote(self):
        conn = ConnFalsa(rowcount=1)
        cambios = rp.procesar([fila(1)], AHORA, anterior_con(date(2026, 11, 12)), None)
        with mock.patch.object(rp, 'execute_values') as ev:
            self.assertEqual(rp.aplicar(conn, cambios), 1)
        sql, valores = ev.call_args.args[1], ev.call_args.args[2]
        for guarda in ('fecha_fin_solicitud IS NOT DISTINCT FROM v.fin_antes',
                       'fecha_inicio_solicitud IS NOT DISTINCT FROM v.inicio_antes',
                       'fecha_inicio_origen IS NOT DISTINCT FROM v.inicio_origen_antes',
                       'fecha_fin_origen IS NOT DISTINCT FROM v.fin_origen_antes'):
            self.assertIn(guarda, sql)
        self.assertEqual(valores, [(1, None, date(2026, 12, 2), 'Abierta', None, 'calculada',
                                    None, date(2026, 11, 12), None, None)])
        self.assertEqual(rp.PLANTILLA.count('%s'), len(valores[0]))
        self.assertEqual(conn.commits, 1)

    def test_lotes(self):
        conn = ConnFalsa()
        cambios = rp.procesar([fila(i) for i in range(1, rp.LOTE + 2)], AHORA, anterior_con(date(2026, 11, 12)),
                              None)
        with mock.patch.object(rp, 'execute_values') as ev:
            rp.aplicar(conn, cambios)
        self.assertEqual(ev.call_count, 2)
        self.assertEqual(conn.commits, 2)


class MainTest(unittest.TestCase):
    def ejecutar(self, conn, *extra):
        registro = mock.Mock()
        with tempfile.TemporaryDirectory() as d:
            ruta = os.path.join(d, 'sub', 'plazos.csv')
            with mock.patch.object(rp, 'execute_values') as ev, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                codigo = rp.main(['--csv', ruta, *extra], conectar_tx=lambda: conn,
                                 conectar_registro=lambda: registro, ahora=AHORA,
                                 anterior=anterior_con(date(2026, 11, 12)))
            with open(ruta, encoding='utf-8') as fh:
                filas_csv = list(csv.DictReader(fh))
        return codigo, ev, registro, out.getvalue(), filas_csv

    def test_ensayo_no_escribe(self):
        conn = ConnFalsa([fila(1), fila(2, fin=date(2026, 12, 15))])
        codigo, ev, registro, out, filas_csv = self.ejecutar(conn)
        self.assertEqual(codigo, 0)
        self.assertTrue(conn.readonly)
        ev.assert_not_called()
        self.assertEqual(conn.commits, 0)
        self.assertIn('[ENSAYO]', out)
        self.assertIn('fin bdns: 1', out)
        self.assertEqual(len(filas_csv), 2)
        f = filas_csv[0]
        self.assertEqual((f['codigo_bdns'], f['fin_antes'], f['fin_despues'], f['fin_origen_despues'],
                          f['estado_antes'], f['estado_despues'], f['candidata'], f['cambia']),
                         ('940001', '2026-11-12', '2026-12-02', 'calculada', 'Cerrada', 'Abierta', 'si', 'si'))
        self.assertEqual(list(f), rp.CAMPOS_CSV)

    def test_aplicar_escribe_solo_lo_que_cambia(self):
        conn = ConnFalsa([fila(1), fila(2, text_fin='SIN PLAZO DE SOLICITUD', fin=None, estado='SinDatos')],
                         rowcount=1)
        codigo, ev, registro, out, filas_csv = self.ejecutar(conn, '--aplicar')
        self.assertEqual(codigo, 0)
        self.assertFalse(conn.readonly)
        self.assertEqual([v[0] for v in ev.call_args.args[2]], [1])
        self.assertEqual(conn.commits, 1)
        self.assertIn('Cerrada -> Abierta: 1', out)
        self.assertEqual(len(filas_csv), 2)

    def test_codigo(self):
        conn = ConnFalsa()
        self.ejecutar(conn, '--codigo', '941582')
        params = conn.cur.__enter__.return_value.execute.call_args.args[1]
        self.assertEqual(params, {'codigo': '941582'})

    def test_csv_obligatorio(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            rp.argumentos([])


def _hay_ref_anterior():
    try:
        subprocess.run(['git', 'cat-file', '-e', f'{rp.REF_ANTERIOR}:keywords/resolucion_fechas.py'],
                       cwd=RAIZ, check=True, capture_output=True)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


@unittest.skipUnless(_hay_ref_anterior(), 'sin el historial de git del analizador anterior')
class AnalizadorAnteriorTest(unittest.TestCase):
    def test_carga_y_calcula_como_entonces(self):
        anterior = rp.cargar_analizador_anterior()
        r = anterior({'textFin': '10 días hábiles desde la publicación', 'descripcion': 'x'},
                     datetime(2026, 11, 11), ahora=AHORA)
        self.assertEqual(r['fechaFin'].date(), date(2026, 11, 25))
        # El fallo que motivó el cambio: «Quince» no lo entendía y caía en «día siguiente».
        r = anterior({'textFin': 'Quince días hábiles desde el día siguiente a la publicación', 'descripcion': 'x'},
                     datetime(2026, 11, 11), ahora=AHORA)
        self.assertEqual(r['fechaFin'].date(), date(2026, 11, 12))


if __name__ == '__main__':
    unittest.main()
