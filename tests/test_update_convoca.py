import unittest
from datetime import date, datetime
from unittest import mock

import updateConvoca
from keywords.resolucion_fechas import resolver_fechas

HOY = datetime(2026, 11, 3, 10, 30)


def fila(estado='Abierta', inicio=None, fin=None, text_inicio=None, text_fin=None,
         abierto=False, id_=1):
    return {
        'id': id_, 'descripcion': 'Ayudas de prueba', 'fecha_recepcion': date(2026, 1, 10),
        'fecha_inicio_solicitud': inicio, 'fecha_fin_solicitud': fin,
        'text_inicio': text_inicio, 'text_fin': text_fin,
        'abierto_indefinido': abierto, 'estado_vigencia': estado,
    }


class ResolverFechasPorDiaTest(unittest.TestCase):
    def test_el_dia_de_fin_sigue_abierta(self):
        dat = {'fechaFinSolicitud': '2026-11-03'}
        self.assertEqual(resolver_fechas(dat, None, ahora=HOY)['estadoVigencia'], 'Abierta')

    def test_el_dia_siguiente_al_fin_esta_cerrada(self):
        dat = {'fechaFinSolicitud': '2026-11-02'}
        self.assertEqual(resolver_fechas(dat, None, ahora=HOY)['estadoVigencia'], 'Cerrada')

    def test_el_dia_de_inicio_ya_esta_abierta(self):
        dat = {'fechaInicioSolicitud': '2026-11-03', 'fechaFinSolicitud': '2026-12-01'}
        self.assertEqual(resolver_fechas(dat, None, ahora=HOY)['estadoVigencia'], 'Abierta')

    def test_antes_del_inicio_esta_pendiente(self):
        dat = {'fechaInicioSolicitud': '2026-11-04', 'fechaFinSolicitud': '2026-12-01'}
        self.assertEqual(resolver_fechas(dat, None, ahora=HOY)['estadoVigencia'], 'Pendiente')


class EstadoActualTest(unittest.TestCase):
    def test_abierta_vencida_pasa_a_cerrada(self):
        self.assertEqual(updateConvoca.estado_actual(fila(fin=date(2026, 9, 17)), HOY), 'Cerrada')

    def test_pendiente_que_ya_empezo_pasa_a_abierta(self):
        f = fila('Pendiente', inicio=date(2026, 11, 1), fin=date(2026, 12, 1))
        self.assertEqual(updateConvoca.estado_actual(f, HOY), 'Abierta')

    def test_pendiente_vencida_pasa_a_cerrada(self):
        f = fila('Pendiente', inicio=date(2026, 6, 1), fin=date(2026, 6, 20))
        self.assertEqual(updateConvoca.estado_actual(f, HOY), 'Cerrada')

    def test_pendiente_futura_sigue_pendiente(self):
        f = fila('Pendiente', inicio=date(2026, 12, 1), fin=date(2027, 1, 1))
        self.assertEqual(updateConvoca.estado_actual(f, HOY), 'Pendiente')

    def test_sin_fecha_fin_usa_text_fin(self):
        self.assertEqual(updateConvoca.estado_actual(fila(text_fin='17/09/2026'), HOY), 'Cerrada')


class UpdateConvocatoriasTest(unittest.TestCase):
    def test_solo_actualiza_las_que_cambian(self):
        db = mock.Mock()
        filas = [
            fila('Abierta', fin=date(2026, 9, 17), id_=1),                          # -> Cerrada
            fila('Abierta', fin=date(2026, 12, 1), id_=2),                          # sin cambio
            fila('Pendiente', inicio=date(2026, 11, 1), fin=date(2026, 12, 1), id_=3),  # -> Abierta
        ]
        with mock.patch.object(updateConvoca.datBBDD, 'conect_database', return_value=db), \
             mock.patch.object(updateConvoca.datBBDD, 'select_convocatorias_vigencia_temporal',
                               return_value=filas), \
             mock.patch.object(updateConvoca.datBBDD, 'update_date') as update_date, \
             mock.patch.object(updateConvoca, 'datetime') as dt:
            dt.now.return_value = HOY
            updateConvoca.updateConvocatorias()

        update_date.assert_has_calls([mock.call(db, 1, 'Cerrada'), mock.call(db, 3, 'Abierta')])
        self.assertEqual(update_date.call_count, 2)
        db.close.assert_called_once()

    def test_fallo_en_una_fila_se_registra_y_sigue(self):
        db = mock.Mock()
        filas = [fila('Abierta', fin=date(2026, 9, 17), id_=1),
                 fila('Abierta', fin=date(2026, 9, 18), id_=2)]
        with mock.patch.object(updateConvoca.datBBDD, 'conect_database', return_value=db), \
             mock.patch.object(updateConvoca.datBBDD, 'select_convocatorias_vigencia_temporal',
                               return_value=filas), \
             mock.patch.object(updateConvoca.datBBDD, 'update_date',
                               side_effect=[RuntimeError('UPDATE rechazado'), None]) as update_date, \
             mock.patch.object(updateConvoca, 'datetime') as dt, \
             mock.patch('builtins.print'):
            dt.now.return_value = HOY
            updateConvoca.updateConvocatorias()

        self.assertEqual(update_date.call_count, 2)
        inserts = [c for c in db.query.call_args_list
                   if 'INSERT INTO errores_procesamiento' in c.args[0]]
        self.assertEqual(len(inserts), 1)
        self.assertEqual(inserts[0].kwargs['data'][1:5], ('updateConvoca', 'cierre', None, 1))


if __name__ == '__main__':
    unittest.main()
