import contextlib
import io
import unittest
from unittest import mock

import updateInfo
from keywords import datBBDD


def fila(id_, codigo, grupo=1, estado='Abierta', revisada=None):
    return {'id': id_, 'codigo_bdns': codigo, 'grupo': grupo, 'estado_vigencia': estado,
            'revisada_at': revisada}


class UpdateInfoTest(unittest.TestCase):
    def ejecutar(self, filas, resultados=(), update_side_effect=None, **kwargs):
        """`resultados`: el de cada fila, en orden, como lo devolvería
        procesar_convocatorias (un dict por código)."""
        db = mock.Mock()
        por_codigo = {str(f['codigo_bdns']): r for f, r in zip(filas, resultados)}
        salida = io.StringIO()
        with mock.patch.object(updateInfo.datBBDD, 'conect_database', return_value=db), \
             mock.patch.object(updateInfo.datBBDD, 'select_convocatorias_a_revisar',
                               return_value=filas) as seleccionar, \
             mock.patch.object(updateInfo.datBBDD, 'select_convocatoria_por_codigo',
                               return_value=filas) as por_cod, \
             mock.patch.object(updateInfo.datBBDD, 'contar_convocatorias_a_revisar',
                               return_value={1: 7, 3: 2}), \
             mock.patch.object(updateInfo.datBBDD, 'procesar_convocatorias',
                               return_value=por_codigo) as procesar, \
             mock.patch.object(updateInfo.datBBDD, 'update_date',
                               side_effect=update_side_effect) as update_date, \
             contextlib.redirect_stdout(salida):
            codigo = updateInfo.updateInfo(**kwargs)
        self.seleccionar, self.por_codigo, self.codigo = seleccionar, por_cod, codigo
        return db, procesar, update_date, salida.getvalue()

    def test_con_error_no_cierra(self):
        _, procesar, update_date, _ = self.ejecutar([fila(1, '11')], ['error'])
        update_date.assert_not_called()
        self.assertEqual(procesar.call_args.args[:3], (['11'], mock.ANY, 'UPDATE'))
        self.assertEqual(procesar.call_args.kwargs, {'pausa': 0.5})
        self.assertEqual(self.codigo, 0)

    def test_una_sola_llamada_con_todas_las_filas_y_el_tope(self):
        _, procesar, _, salida = self.ejecutar(
            [fila(1, '11'), fila(2, 22, grupo=2), fila(3, '33', grupo=3)], ['ok', 'ok', 'ok'],
            limite=40)
        procesar.assert_called_once()
        self.assertEqual(procesar.call_args.args[0], ['11', '22', '33'])
        self.assertEqual(self.seleccionar.call_args.args[1], 40)
        self.assertIn('Convocatorias a revisar: 3', salida)
        self.assertIn('Resultados: ok: 3', salida)

    def test_limite_por_defecto(self):
        self.ejecutar([], [])
        self.assertEqual(self.seleccionar.call_args.args[1], 2000)

    def test_solo_cierra_las_que_no_existen_en_un_lote_mixto(self):
        db, _, update_date, salida = self.ejecutar(
            [fila(1, '11'), fila(2, '22'), fila(3, '33'), fila(4, '44')],
            ['ok', 'no_existe', 'error', 'no_canonica'])
        self.assertEqual(update_date.call_args_list, [mock.call(db, 2), mock.call(db, 4)])
        self.assertIn('Resultados: error: 1 · no_canonica: 1 · no_existe: 1 · ok: 1', salida)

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

    def test_codigo_revisa_esa_aunque_no_toque(self):
        _, procesar, _, _ = self.ejecutar([fila(5, '934425', grupo=3, estado='Cerrada')], ['ok'],
                                          codigo='934425')
        self.por_codigo.assert_called_once_with(mock.ANY, '934425')
        self.seleccionar.assert_not_called()
        self.assertEqual(procesar.call_args.args[0], ['934425'])

    def test_codigo_que_no_existe(self):
        _, procesar, _, salida = self.ejecutar([], codigo='1')
        procesar.assert_not_called()
        self.assertEqual(self.codigo, 1)
        self.assertIn('[ERROR] La convocatoria 1 no está guardada.', salida)

    def test_dry_run_ni_bdns_ni_escritura(self):
        db, procesar, update_date, salida = self.ejecutar(
            [fila(1, '11'), fila(2, '22', grupo=2, estado='SinDatos', revisada='2026-11-10')],
            dry_run=True)
        procesar.assert_not_called()
        update_date.assert_not_called()
        db.query.assert_not_called()          # ni siquiera el registro de errores
        self.assertIn('Tocan revisar hoy: grupo 1', salida)
        self.assertIn(': 7 · grupo 2', salida)
        self.assertIn('[dry-run] Se revisarían 2 (tope 2000)', salida)
        self.assertIn('  · 11 grupo 1 Abierta revisada nunca', salida)
        self.assertIn('  · 22 grupo 2 SinDatos revisada 2026-11-10', salida)
        db.close.assert_called_once()

    def test_fallo_al_seleccionar(self):
        db = mock.Mock()
        with mock.patch.object(updateInfo.datBBDD, 'conect_database', return_value=db), \
             mock.patch.object(updateInfo.datBBDD, 'select_convocatorias_a_revisar',
                               side_effect=RuntimeError('sin conexión')), \
             contextlib.redirect_stdout(io.StringIO()) as salida:
            self.assertEqual(updateInfo.updateInfo(), 1)
        self.assertIn('[ERROR] No se pudo seleccionar', salida.getvalue())

    def test_argumentos(self):
        with mock.patch.object(updateInfo, 'updateInfo', return_value=0) as u:
            self.assertEqual(updateInfo.main(['--limite', '50', '--codigo', '7', '--dry-run']), 0)
        u.assert_called_once_with(limite=50, codigo='7', dry_run=True)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            updateInfo.main(['--limite', '0'])


class SeleccionSqlTest(unittest.TestCase):
    """La consulta de la cadencia: grupos, plazos, orden y tope."""

    def test_consulta(self):
        db = mock.Mock()
        db.query.return_value = []
        datBBDD.select_convocatorias_a_revisar(db, 1500)
        sql, data = db.query.call_args.args[0], db.query.call_args.kwargs['data']
        self.assertEqual(data, (1500,))
        sql = ' '.join(sql.split())
        for trozo in ("WHEN estado_vigencia IN ('Abierta', 'Pendiente') THEN 1",
                      "WHEN estado_vigencia IN ('Indefinida', 'SinDatos')",
                      "fecha_fin_origen IN ('calculada', 'texto')",
                      "fecha_fin_solicitud >= CURRENT_DATE - 90) THEN 2",
                      "ELSE 3 END",
                      "FROM convocatorias WHERE codigo_bdns ~ '^[0-9]+$'",
                      "revisada_at IS NULL",
                      "grupo = 1 AND revisada_at::date < CURRENT_DATE",
                      "grupo = 2 AND revisada_at::date <= CURRENT_DATE - 7",
                      "grupo = 3 AND revisada_at::date <= CURRENT_DATE - 30",
                      "ORDER BY grupo, revisada_at NULLS FIRST, id DESC LIMIT %s"):
            self.assertIn(trozo, sql)

    def test_recuento_y_por_codigo(self):
        db = mock.Mock()
        db.query.return_value = [(1, 900), (2, 3000)]
        self.assertEqual(datBBDD.contar_convocatorias_a_revisar(db), {1: 900, 2: 3000})
        self.assertIn('GROUP BY grupo', db.query.call_args.args[0])
        db.query.return_value = []
        datBBDD.select_convocatoria_por_codigo(db, 934425)
        self.assertEqual(db.query.call_args.kwargs['data'], ('934425',))


if __name__ == '__main__':
    unittest.main()
