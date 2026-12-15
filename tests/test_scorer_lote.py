"""scorer: cálculo puro (calcular_resultado) separado del guardado por lotes
(guardar_lote). Sin base de datos: se cuenta lo que llega a ejecutar_lote."""
import ast
import json
import pathlib
import unittest
from unittest import mock

from keywords import scorer


def detalle(id_, **extra):
    dat = {
        'id': id_, 'codigoBDNS': str(id_), 'tipoConvocatoria': 'Concurrencia competitiva - canónica',
        'descripcion': 'Ayudas a la digitalización de pymes', 'presupuestoTotal': 250000,
        'descripcionBasesReguladoras': 'Orden de bases reguladoras',
        'instrumentos': [{'descripcion': 'SUBVENCIÓN Y ENTREGA DINERARIA SIN CONTRAPRESTACIÓN '}],
        'tiposBeneficiarios': [{'descripcion': 'PYME Y PERSONAS FÍSICAS QUE DESARROLLAN ACTIVIDAD ECONÓMICA'}],
        'sectores': [{'codigo': 'C', 'descripcion': 'INDUSTRIA MANUFACTURERA'}],
        'regiones': [{'descripcion': 'ES70 - CANARIAS'}],
    }
    dat.update(extra)
    return dat


CASOS = [
    detalle(1),
    detalle(2, presupuestoTotal=None, instrumentos=[], tiposBeneficiarios=[], regiones=[]),
    detalle(3, descripcion='Préstamos participativos', presupuestoTotal=5_000_000,
            tipoConvocatoria='Concesión directa - canónica'),
]


class CalcularResultadoTest(unittest.TestCase):
    def test_igual_que_el_calculo_de_la_ingesta_de_antes(self):
        pesos, umbrales = scorer.PESOS_DEFAULT, scorer.UMBRALES_DEFAULT
        for dat in CASOS:
            r = scorer.calcular_resultado(dat, pesos, umbrales)
            antes = scorer.calcular_score_completo(dat, pesos, umbrales, scorer._historial_vacio())
            self.assertEqual({k: r[k] for k in antes}, antes)
            self.assertEqual(r['convocatoria_id'], dat['id'])
            self.assertEqual(json.loads(r['pesos_snapshot']), pesos)
            self.assertEqual(r['v9_estado'], 'pendiente')
            self.assertEqual(r['criterios']['v9_historial'], 1)

    def test_el_modulo_no_importa_red(self):
        arbol = ast.parse(pathlib.Path(scorer.__file__).read_text(encoding='utf-8'))
        importados = set()
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Import):
                importados |= {a.name.split('.')[0] for a in nodo.names}
            elif isinstance(nodo, ast.ImportFrom):
                importados.add((nodo.module or '').split('.')[0])
                importados |= {a.name for a in nodo.names}
        for prohibido in ('requests', 'httpx', 'urllib', 'historial'):
            self.assertNotIn(prohibido, importados)


class GuardarLoteTest(unittest.TestCase):
    def test_tres_resultados_una_sentencia(self):
        db = mock.Mock()
        resultados = [scorer.calcular_resultado(d, scorer.PESOS_DEFAULT, scorer.UMBRALES_DEFAULT)
                      for d in CASOS]
        scorer.guardar_lote(db, resultados)

        db.ejecutar_lote.assert_called_once()
        db.query.assert_not_called()
        sql, filas = db.ejecutar_lote.call_args.args
        plantilla = db.ejecutar_lote.call_args.kwargs['template']
        self.assertIn('UPDATE scoring_results s SET es_vigente = FALSE', sql)
        self.assertIn('INSERT INTO scoring_results', sql)
        self.assertIn('UPDATE convocatorias c', sql)
        self.assertEqual(sql.count('%s'), 1)
        self.assertEqual(plantilla.count('%s'), len(filas[0]))
        self.assertIn('%s::jsonb', plantilla)

        self.assertEqual([f[0] for f in filas], [1, 2, 3])
        r = resultados[0]
        self.assertEqual(filas[0], (1, *(r['criterios'][k] for k in scorer._CRITERIOS),
                                    r['score_raw'], r['score_pct'], r['nivel'],
                                    r['pesos_snapshot'], 'pendiente'))

    def test_calcular_y_guardar_es_un_lote_de_uno(self):
        db = mock.Mock()
        db.query.return_value = [(scorer.PESOS_DEFAULT, scorer.UMBRALES_DEFAULT)]
        scorer.calcular_y_guardar(CASOS[0], db)
        db.query.assert_called_once()                     # config activa
        filas = db.ejecutar_lote.call_args.args[1]
        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0][0], 1)

    def test_calcular_y_guardar_propaga_el_error(self):
        db = mock.Mock()
        db.query.return_value = []
        db.ejecutar_lote.side_effect = RuntimeError('CHECK violado')
        with self.assertRaises(RuntimeError):
            scorer.calcular_y_guardar(CASOS[0], db)


if __name__ == '__main__':
    unittest.main()
