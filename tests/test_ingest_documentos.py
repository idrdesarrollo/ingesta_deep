"""ingest_documentos.py sin fitz, torch ni sentence-transformers: la
descarga/extracción y el modelo se simulan y la conexión es falsa."""
import contextlib
import io
import sys
import unittest
from unittest import mock

import requests

import ingest_documentos as ingest
from keywords.registro_errores import Ejecucion

TEXTO = "Artículo 1. Objeto\n" + "Texto de las bases reguladoras. " * 20


class DbRegistro:
    """Conexión del registro (autocommit). Anota en `orden` cada sentencia."""

    def __init__(self, orden, falla=False):
        self.orden = orden
        self.sentencias = []
        self.falla = falla

    def query(self, sql, data=None):
        self.sentencias.append((sql, data))
        self.orden.append('registro:' + sql.split()[0])
        if self.falla:
            raise RuntimeError('registro caído')
        return []

    def errores(self):
        return [d for s, d in self.sentencias if 'INSERT INTO errores_procesamiento' in s]


class ConnFalsa:
    def __init__(self, orden, filas):
        self.orden = orden
        self.cur = mock.Mock()
        self.cur.fetchall.return_value = filas

    def cursor(self):
        return self.cur

    def commit(self):
        self.orden.append('commit')

    def rollback(self):
        self.orden.append('rollback')


class Modelo:
    def encode(self, textos, **kwargs):
        return [[0.0] * 3 for _ in textos]


def fila(doc_id):
    return (doc_id, 900123, '123456', f'https://bdns/doc/{doc_id}', f'doc{doc_id}.pdf')


def http_error(status):
    respuesta = mock.Mock(status_code=status)
    return requests.HTTPError(f'{status} Client Error', response=respuesta)


class ProcesarTest(unittest.TestCase):
    def procesar(self, filas, obtener, falla_registro=False):
        orden = []
        db = DbRegistro(orden, falla=falla_registro)
        ejecucion = Ejecucion(db, 'ingest_documentos')
        conn = ConnFalsa(orden, filas)
        with mock.patch.object(ingest, 'execute_batch',
                               side_effect=lambda cur, sql, f: orden.append(f'chunks:{f[0][0]}')), \
             contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()):
            ingest.procesar(conn, Modelo(), ejecucion, obtener=obtener)
        return db, conn, orden, ejecucion

    def test_404_registra_y_sigue_con_el_siguiente(self):
        def obtener(url):
            if url.endswith('/555'):
                raise http_error(404)
            return TEXTO

        db, _, orden, _ = self.procesar([fila(555), fila(556)], obtener)

        (data,) = db.errores()
        self.assertEqual(data[1:6], ('ingest_documentos', 'documento', '123456', 900123, 555))
        self.assertEqual(data[6], 'HTTPError')
        self.assertEqual(data[7], 404)
        self.assertIn('"url": "https://bdns/doc/555"', data[10])
        self.assertIn('"nombre": "doc555.pdf"', data[10])
        self.assertIn('rollback', orden)
        self.assertIn('chunks:556', orden)                 # el siguiente se procesó

    def test_sin_texto_registra_sin_texto_extraible(self):
        db, _, orden, _ = self.procesar([fila(7)], lambda url: '   ')
        (data,) = db.errores()
        self.assertEqual(data[6], 'SinTextoExtraible')
        self.assertIsNone(data[7])
        self.assertNotIn('commit', orden)

    def test_excepcion_de_extraccion_sin_http_status(self):
        def obtener(url):
            raise RuntimeError('PDF corrupto')
        db, _, _, _ = self.procesar([fila(8)], obtener)
        (data,) = db.errores()
        self.assertEqual((data[6], data[7]), ('RuntimeError', None))

    def test_exito_commit_y_luego_cierra_los_errores(self):
        db, _, orden, ejecucion = self.procesar([fila(9)], lambda url: TEXTO)
        self.assertEqual(db.errores(), [])
        self.assertEqual(orden, ['chunks:9', 'commit', 'registro:UPDATE'])
        sql, data = db.sentencias[-1]
        self.assertIn("e.etapa = 'documento'", sql)
        self.assertEqual(data, ('resuelto', ejecucion.id, 9))

    def test_un_fallo_al_registrar_no_corta_el_bucle(self):
        def obtener(url):
            raise http_error(500)
        db, _, orden, ejecucion = self.procesar([fila(1), fila(2), fila(3)], obtener,
                                               falla_registro=True)
        self.assertEqual(orden.count('rollback'), 3)
        self.assertEqual(ejecucion.errores, 3)


class SeleccionTest(unittest.TestCase):
    def test_la_consulta_excluye_agotados_y_descartados(self):
        sql, params = ingest.consulta_seleccion(None)
        self.assertIn('c.codigo_bdns', sql)
        self.assertIn("count(*) FILTER (WHERE e.estado = 'pendiente') >= %s", sql)
        self.assertIn("count(*) FILTER (WHERE e.estado = 'descartado') > 0", sql)
        self.assertIn('d.id NOT IN', sql)
        self.assertNotIn('LIMIT', sql)
        self.assertEqual(params, (3,))

    def test_limite_de_documentos(self):
        sql, params = ingest.consulta_seleccion('20')
        self.assertTrue(sql.rstrip().endswith('LIMIT %s'))
        self.assertEqual(params, (3, 20))

    def test_no_importa_dependencias_de_la_imagen(self):
        for modulo in ('fitz', 'torch', 'sentence_transformers'):
            self.assertNotIn(modulo, sys.modules.get('ingest_documentos').__dict__)


# Lo que da PyMuPDF con un PDF de fuentes sin mapa Unicode (documento 75123,
# convocatoria 944486): 22.000 caracteres sin una palabra.
ILEGIBLE = ("%9:(31,3/ / 7;<=>?@ABC/DEDFGDEDH./I;/>%/@=C<;J;7K%/I;/%07A@?>L?7%./0%C%I;7K%./"
            "5?CI=/ 7?7%>/M/5;IA=/%5NA;CL;./O=7/>%/P?;/<;/O?N>A@%/>%/@=CQ=@%L=7A%/ORN>A@%/ ") * 10


class TextoLegibleTest(unittest.TestCase):
    def obtener(self, extraido):
        ocr = mock.Mock(return_value=TEXTO)
        with mock.patch.object(ingest, 'descargar_pdf', return_value=b'%PDF'), \
             mock.patch.object(ingest, 'extraer_texto', return_value=extraido), \
             mock.patch.object(ingest, 'intentar_ocr', ocr):
            return ingest.obtener_texto('https://bdns/doc/1'), ocr

    def test_texto_ilegible_pasa_a_ocr(self):
        texto, ocr = self.obtener(ILEGIBLE)
        self.assertFalse(ingest.legible(ILEGIBLE))
        ocr.assert_called_once_with(b'%PDF')
        self.assertEqual(texto, TEXTO)

    def test_texto_legible_no_pasa_a_ocr(self):
        texto, ocr = self.obtener(TEXTO)
        ocr.assert_not_called()
        self.assertEqual(texto, TEXTO)

    def test_tablas_de_cifras_son_legibles(self):
        tabla = "Anualidad 2027: 150.000,00 € | Aplicación 12.345.678 | Línea 3 " * 20
        self.assertTrue(ingest.legible(tabla))

    def test_casi_sin_texto_sigue_pasando_a_ocr(self):
        _, ocr = self.obtener("Página 1")
        ocr.assert_called_once()


CUERPO = "Texto de las bases reguladoras de la convocatoria. " * 4    # ~200 caracteres


class TrocearTest(unittest.TestCase):
    def test_cada_titulo_abre_fragmento_con_su_propio_titulo(self):
        # Antes, la sección se actualizaba antes de cerrar el fragmento: el
        # texto del artículo 1 se guardaba con el título del artículo 2.
        texto = (f"Artículo 1. Objeto\n{CUERPO}\nArtículo 2. Beneficiarios\n{CUERPO}\n"
                 f"Article 3. Quantia\n{CUERPO}")
        chunks = ingest.trocear(texto, max_chars=1800)
        self.assertEqual([s for s, _ in chunks],
                         ["Artículo 1. Objeto", "Artículo 2. Beneficiarios", "Article 3. Quantia"])
        for seccion, txt in chunks:
            self.assertTrue(txt.startswith(seccion))
            self.assertEqual(txt.count("Art"), 1)       # sin solapamiento entre secciones

    def test_cita_al_inicio_de_linea_no_cambia_la_seccion(self):
        texto = (f"Artículo 4. Plazo de presentación\n{CUERPO}\n"
                 "artículo 68.2 de la Ley 39/2015, de 1 de octubre, se le requerirá.\n"
                 "Artículo 5 de la Ley 38/2003, General de Subvenciones.\n" + CUERPO)
        chunks = ingest.trocear(texto)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0][0], "Artículo 4. Plazo de presentación")

    def test_elemento_de_lista_largo_no_es_seccion(self):
        item = ("1. Los solicitantes deberán presentar la solicitud en el plazo de un mes "
                "desde la publicación del extracto en el diario oficial.")
        chunks = ingest.trocear(f"Base 6. Solicitudes\n{item}\n{CUERPO}")
        self.assertEqual([s for s, _ in chunks], ["Base 6. Solicitudes"])

    def test_gallego_catalan_y_euskera(self):
        texto = (f"Artigo 1. Obxecto\n{CUERPO}\nArticle 2. Persones beneficiàries\n{CUERPO}\n"
                 f"3. artikulua. Onuradunak\n{CUERPO}")
        self.assertEqual([s for s, _ in ingest.trocear(texto)],
                         ["Artigo 1. Obxecto", "Article 2. Persones beneficiàries",
                          "3. artikulua. Onuradunak"])

    def test_seccion_larga_se_parte_y_hereda_el_titulo(self):
        texto = "Artículo 7. Gastos subvencionables\n" + "\n".join([CUERPO] * 6)
        chunks = ingest.trocear(texto, max_chars=500, overlap=50)
        self.assertGreater(len(chunks), 1)
        self.assertEqual({s for s, _ in chunks}, {"Artículo 7. Gastos subvencionables"})
        self.assertTrue(all(len(t) <= 500 + 50 for _, t in chunks))

    def test_titulos_seguidos_van_juntos_con_el_ultimo(self):
        texto = f"Preámbulo sin título. {CUERPO}\nCAPÍTULO I\nArtículo 1. Objeto\n{CUERPO}"
        chunks = ingest.trocear(texto)
        self.assertEqual([s for s, _ in chunks], [None, "Artículo 1. Objeto"])
        self.assertTrue(chunks[1][1].startswith("CAPÍTULO I Artículo 1. Objeto"))

    def test_elemento_de_lista_partido_por_el_pdf_no_abre_seccion(self):
        texto = (f"Base 7. Requisitos\n{CUERPO}\n3. Era berean, ezingo dira erakunde onuradun izan\n"
                 f"izaera bereko dirulaguntzen edo laguntzen esparruan.\n{CUERPO}")
        self.assertEqual([s for s, _ in ingest.trocear(texto)], ["Base 7. Requisitos"])


class BloqueAlInsertarTest(unittest.TestCase):
    def filas(self, texto):
        capturadas = []
        cur = mock.Mock()
        with mock.patch.object(ingest, 'execute_batch',
                               side_effect=lambda c, sql, f: capturadas.extend(f)), \
             contextlib.redirect_stdout(io.StringIO()):
            ingest.procesar_documento(mock.Mock(), cur, fila(1), Modelo(), mock.Mock(),
                                      obtener=lambda url: texto)
        return capturadas

    def test_bloque_por_titulo_solo_con_el_titulo_dentro(self):
        texto = f"Artículo 5. Beneficiarios\n" + "\n".join([CUERPO] * 12)   # > 1 fragmento
        filas = self.filas(texto)
        self.assertGreater(len(filas), 1)
        self.assertEqual(filas[0][7:], ("beneficiarios", "titulo", ingest.VERSION_TITULO))
        for f in filas[1:]:                       # heredan el título pero no lo contienen
            self.assertEqual(f[3], "Artículo 5. Beneficiarios")
            self.assertEqual(f[7:], (None, None, None))

    def test_sin_titulo_o_sin_bloque_queda_null(self):
        filas = self.filas(f"Artículo 7\n{CUERPO}\n")
        self.assertEqual(filas[0][7:], (None, None, None))

    def test_insert_con_las_columnas_de_la_011(self):
        self.assertIn("bloque, bloque_origen, bloque_version", ingest.SQL_INSERT_CHUNK)
        self.assertEqual(ingest.SQL_INSERT_CHUNK.count("%s"), 10)


if __name__ == '__main__':
    unittest.main()
