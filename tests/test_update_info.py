import contextlib
import io
import unittest
from unittest import mock

import updateInfo


def fila(id_, codigo):
    return {'id': id_, 'codigo_bdns': codigo}


class UpdateInfoTest(unittest.TestCase):
    def ejecutar(self, filas, resultados, update_side_effect=None):
        """`resultados`: el de cada fila, en orden, como lo devolvería
        procesar_convocatorias (un dict por código)."""
        db = mock.Mock()
        por_codigo = {f['codigo_bdns']: r for f, r in zip(filas, resultados)}
        salida = io.StringIO()
        with mock.patch.object(updateInfo.datBBDD, 'conect_database', return_value=db), \
             mock.patch.object(updateInfo.datBBDD, 'select_convocatorias_abiertas',
                               return_value=filas), \
             mock.patch.object(updateInfo.datBBDD, 'procesar_convocatorias',
                               return_value=por_codigo) as procesar, \
             mock.patch.object(updateInfo.datBBDD, 'update_date',
                               side_effect=update_side_effect) as update_date, \
             contextlib.redirect_stdout(salida):
            updateInfo.updateInfo()
        return db, procesar, update_date, salida.getvalue()

    def test_con_error_no_cierra(self):
        _, procesar, update_date, _ = self.ejecutar([fila(1, '11')], ['error'])
        update_date.assert_not_called()
        self.assertEqual(procesar.call_args.args[:3], (['11'], mock.ANY, 'UPDATE'))

    def test_una_sola_llamada_con_todas_las_filas(self):
        _, procesar, _, _ = self.ejecutar([fila(1, '11'), fila(2, 22), fila(3, '33')],
                                          ['ok', 'ok', 'ok'])
        procesar.assert_called_once()
        self.assertEqual(procesar.call_args.args[0], ['11', '22', '33'])

    def test_solo_cierra_las_que_no_existen_en_un_lote_mixto(self):
        db, _, update_date, _ = self.ejecutar(
            [fila(1, '11'), fila(2, '22'), fila(3, '33'), fila(4, '44')],
            ['ok', 'no_existe', 'error', 'no_canonica'])
        self.assertEqual(update_date.call_args_list, [mock.call(db, 2), mock.call(db, 4)])

    def test_con_ok_no_cierra(self):
        _, _, update_date, _ = self.ejecutar([fila(1, '11')], ['ok'])
        update_date.assert_not_called()

    def test_no_existe_y_no_canonica_cierran(self):
        db, _, update_date, _ = self.ejecutar([fila(1, '11'), fila(2, '22')],
                                              ['no_existe', 'no_canonica'])
        update_date.assert_has_calls([mock.call(db, 1), mock.call(db, 2)])

    def test_fallo_al_cerrar_se_registra_y_sigue(self):
        db, _, update_date, salida = self.ejecutar(
            [fila(1, '11'), fila(2, '22')], ['no_existe', 'no_existe'],
            update_side_effect=[RuntimeError('UPDATE rechazado'), None])

        self.assertEqual(update_date.call_count, 2)
        inserts = [c for c in db.query.call_args_list
                   if 'INSERT INTO errores_procesamiento' in c.args[0]]
        self.assertEqual(len(inserts), 1)
        data = inserts[0].kwargs['data']
        self.assertEqual(data[1:5], ('updateInfo', 'cierre', '11', 1))
        self.assertIn('1 errores registrados', salida)
        db.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
