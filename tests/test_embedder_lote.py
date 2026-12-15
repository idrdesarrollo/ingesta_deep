"""embedder por lotes con el modelo simulado: una llamada a encode y una
sentencia por lote. La similitud con el modelo real se comprueba a mano
(ver openspec/changes/insercion-por-lotes/tasks.md, 3.3)."""
import unittest
from unittest import mock

import numpy as np

from keywords import embedder


def dat(id_, descripcion='Ayudas', bases=None):
    return {'id': id_, 'descripcion': descripcion, 'descripcionBasesReguladoras': bases}


class ModeloFalso:
    def __init__(self):
        self.llamadas = []

    def encode(self, textos, normalize_embeddings):
        self.llamadas.append((list(textos), normalize_embeddings))
        return np.array([[float(i), 0.5] for i in range(len(textos))])


class EmbedderLoteTest(unittest.TestCase):
    def setUp(self):
        self.modelo = ModeloFalso()
        mock.patch.object(embedder, '_get_model', return_value=self.modelo).start()
        self.addCleanup(mock.patch.stopall)

    def test_cinco_convocatorias_un_encode_y_una_sentencia(self):
        db = mock.Mock()
        dats = [dat(i, f'Ayuda {i}', 'Bases') for i in range(1, 6)]
        pares = embedder.textos_para_lote(dats)
        vecs = embedder.calcular_lote(t for _, t in pares)
        embedder.guardar_lote(db, zip([i for i, _ in pares], vecs))

        self.assertEqual(len(self.modelo.llamadas), 1)
        textos, normalizar = self.modelo.llamadas[0]
        self.assertEqual(textos[0], 'Ayuda 1\nBases')
        self.assertIs(normalizar, True)
        db.ejecutar_lote.assert_called_once()
        db.query.assert_not_called()
        sql, filas = db.ejecutar_lote.call_args.args
        self.assertIn('UPDATE convocatorias c SET embedding = v.embedding', sql)
        self.assertEqual(db.ejecutar_lote.call_args.kwargs['template'], '(%s::bigint, %s::vector)')
        self.assertEqual([f[0] for f in filas], [1, 2, 3, 4, 5])
        self.assertEqual(filas[1][1], '[1.00000000,0.50000000]')

    def test_sin_texto_se_salta(self):
        pares = embedder.textos_para_lote([dat(1, ''), dat(2, '  ', '  '), dat(3, None, 'Bases')])
        self.assertEqual(pares, [(3, 'Bases')])

    def test_mismo_texto_que_antes(self):
        d = dat(1, ' Descripción ', ' Bases reguladoras ')
        self.assertEqual(embedder.textos_para_lote([d])[0][1],
                         embedder._texto_para_embedder(d['descripcion'],
                                                       d['descripcionBasesReguladoras']))

    def test_lista_vacia_no_llama_al_modelo(self):
        self.assertEqual(embedder.calcular_lote([]), [])
        self.assertEqual(self.modelo.llamadas, [])

    def test_calcular_y_guardar_es_un_lote_de_uno(self):
        db = mock.Mock()
        embedder.calcular_y_guardar(dat(7, 'Ayuda'), db)
        self.assertEqual(self.modelo.llamadas, [(['Ayuda'], True)])
        self.assertEqual(db.ejecutar_lote.call_args.args[1], [(7, '[0.00000000,0.50000000]')])

    def test_calcular_y_guardar_sin_texto_no_hace_nada(self):
        db = mock.Mock()
        embedder.calcular_y_guardar(dat(7, ''), db)
        self.assertEqual(self.modelo.llamadas, [])
        db.ejecutar_lote.assert_not_called()


if __name__ == '__main__':
    unittest.main()
