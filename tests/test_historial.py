import unittest
from unittest import mock

from keywords import historial

TITULO_HUECO = 'Orden DBF/…../2026, de …..de septiembre, por la que se convocan subvenciones'


def respuesta(status=200, json_=None, texto='', content_type='application/json'):
    r = mock.Mock(status_code=status, text=texto, headers={'content-type': content_type})
    if json_ is None:
        r.json.side_effect = ValueError('Expecting value')
    else:
        r.json.return_value = json_
    return r


class TextoBusquedaTest(unittest.TestCase):
    def test_quita_huecos_que_forman_path_traversal(self):
        t = historial.texto_busqueda(TITULO_HUECO)
        self.assertNotIn('..', t)
        self.assertNotIn('…', t)
        self.assertEqual(t, 'de septiembre, por la que se convocan subvenciones')

    def test_titulo_normal_no_cambia(self):
        t = 'Ayudas a la contratación  de jóvenes. Convocatoria 2026'   # doble espacio incluido
        self.assertEqual(historial.texto_busqueda(t), t)


class BuscarHistorialPrevioTest(unittest.TestCase):
    def test_respuesta_html_es_error_de_bdns(self):
        html = respuesta(texto='<html><title>P&aacute;gina Rechazada</title>',
                         content_type='text/html; charset=iso-8859-1')
        with mock.patch.object(historial.requests, 'get', return_value=html):
            with self.assertRaises(historial.HistorialBDNSError) as ctx:
                historial.buscar_historial_previo(6903, TITULO_HUECO)
        self.assertIn('no JSON', str(ctx.exception))

    def test_envia_el_titulo_sin_huecos(self):
        with mock.patch.object(historial.requests, 'get',
                               return_value=respuesta(json_={'content': []})) as get:
            resultado = historial.buscar_historial_previo(6903, TITULO_HUECO)
        self.assertNotIn('..', get.call_args.kwargs['params']['descripcion'])
        self.assertEqual(resultado['n_similares'], 0)


if __name__ == '__main__':
    unittest.main()
