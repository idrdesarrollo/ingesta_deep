import contextlib
import io
import unittest
from unittest import mock

import requests

from keywords import listar_convocatorias


def respuesta(status=200, json=None):
    r = mock.Mock(status_code=status)
    r.json.return_value = json
    return r


class TraerConvocatoriasTest(unittest.TestCase):
    def traer(self, respuestas):
        ejecucion = mock.Mock()
        params = {'fechaDesde': '01/09/2026', 'fechaHasta': '02/09/2026'}

        def get(url, params, timeout):
            self.assertEqual(timeout, 60)
            r = respuestas(params.get('page'))
            if isinstance(r, Exception):
                raise r
            return r

        with mock.patch.object(listar_convocatorias.requests, 'get', side_effect=get), \
             contextlib.redirect_stdout(io.StringIO()):
            codigos = listar_convocatorias.traer_convocatorias(params, ejecucion)
        return codigos, ejecucion

    def test_falla_la_pagina_3_de_10(self):
        def respuestas(pagina):
            if pagina is None:                       # primera petición: total de páginas
                return respuesta(json={'totalPages': 9})
            if pagina == 3:
                return respuesta(503)
            return respuesta(json={'content': [{'numeroConvocatoria': f'{pagina}00'}]})

        codigos, ejecucion = self.traer(respuestas)

        self.assertEqual(len(codigos), 9)
        self.assertNotIn('300', codigos)
        ejecucion.registrar.assert_called_once()
        args, kwargs = ejecucion.registrar.call_args
        self.assertEqual(args[0], 'listado')
        self.assertEqual(kwargs['http_status'], 503)
        self.assertEqual(kwargs['contexto']['pagina'], 3)
        self.assertEqual(kwargs['contexto']['params']['fechaDesde'], '01/09/2026')
        self.assertEqual(kwargs['contexto']['params']['page'], 3)

    def test_excepcion_en_una_pagina_se_registra_y_sigue(self):
        def respuestas(pagina):
            if pagina is None:
                return respuesta(json={'totalPages': 1})
            if pagina == 0:
                return requests.Timeout('lento')
            return respuesta(json={'content': [{'numeroConvocatoria': '1'}]})

        codigos, ejecucion = self.traer(respuestas)
        self.assertEqual(codigos, ['1'])
        self.assertIsInstance(ejecucion.registrar.call_args.args[1], requests.Timeout)

    def test_falla_la_primera_peticion(self):
        codigos, ejecucion = self.traer(lambda pagina: respuesta(500))
        self.assertEqual(codigos, [])
        ejecucion.registrar.assert_called_once()
        self.assertEqual(ejecucion.registrar.call_args.args[0], 'listado')

    def test_primera_peticion_sin_red(self):
        codigos, ejecucion = self.traer(lambda pagina: requests.ConnectionError('sin red'))
        self.assertEqual(codigos, [])
        ejecucion.registrar.assert_called_once()


if __name__ == '__main__':
    unittest.main()
