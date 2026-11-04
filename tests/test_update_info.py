import contextlib
import io
import unittest
from unittest import mock

import updateInfo


def fila(id_, codigo):
    return {'id': id_, 'codigo_bdns': codigo}


class UpdateInfoTest(unittest.TestCase):
    def ejecutar(self, filas, resultados, update_side_effect=None):
        db = mock.Mock()
        salida = io.StringIO()
        with mock.patch.object(updateInfo.datBBDD, 'conect_database', return_value=db), \
             mock.patch.object(updateInfo.datBBDD, 'select_convocatorias_abiertas',
                               return_value=filas), \
             mock.patch.object(updateInfo.datBBDD, 'consultar_convotaria',
                               side_effect=resultados) as consultar, \
             mock.patch.object(updateInfo.datBBDD, 'update_date',
                               side_effect=update_side_effect) as update_date, \
             contextlib.redirect_stdout(salida):
            updateInfo.updateInfo()
        return db, consultar, update_date, salida.getvalue()

    def test_con_error_no_cierra(self):
        _, consultar, update_date, _ = self.ejecutar([fila(1, '11')], ['error'])
        update_date.assert_not_called()
        self.assertEqual(consultar.call_args.args[:3], ('11', mock.ANY, 'UPDATE'))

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
