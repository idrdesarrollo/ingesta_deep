"""Caché por ejecución de datBBDD: órganos, catálogos y configuración de
scoring. Base de datos falsa con las tablas organos y catalogo_items en
memoria; el catálogo de órganos de BDNS (HTTP) se simula."""
import unittest
from unittest import mock

import pandas as pd

from keywords import datBBDD


def _normalizar(sql):
    return ' '.join(sql.split())


class DbFalsa:
    def __init__(self, organos=(), catalogos=(), catalogo_sin_fila=False):
        self.organos = [list(o) for o in organos]      # [id, n1, n2, n3, id_bdns]
        self.catalogos = list(catalogos)               # (tipo, codigo, id)
        self.catalogo_sin_fila = catalogo_sin_fila
        self.sentencias = []

    def query(self, sql, data=None):
        s = _normalizar(sql)
        self.sentencias.append((s, data))
        if s.startswith("SELECT id, nivel1, COALESCE(nivel2,'')"):
            return [(o[0], o[1], o[2] or '', o[3] or '', o[4]) for o in self.organos]
        if s.startswith('SELECT tipo, codigo, id FROM catalogo_items'):
            return list(self.catalogos)
        if s.startswith('SELECT pesos, umbrales FROM scoring_config'):
            return [({'v1': 2.0}, {'azul': 90})]
        if s.startswith('SELECT id, id_bdns_nivel3 FROM organos'):
            return [(o[0], o[4]) for o in self.organos
                    if (o[1], o[2] or '', o[3] or '') == tuple(data)][:1]
        if s.startswith('INSERT INTO organos'):
            nuevo = len(self.organos) + 100
            self.organos.append([nuevo, data[0], data[1], data[2], data[4]])
            return [(nuevo,)]
        if s.startswith('INSERT INTO catalogo_items'):
            if self.catalogo_sin_fila:
                return []
            nuevo = len(self.catalogos) + 500
            self.catalogos.append((data[0], data[1], nuevo))
            return [(nuevo,)]
        if s.startswith('SELECT id FROM catalogo_items'):
            return [(999,)]
        return None

    def contar(self, prefijo):
        return len([s for s, _ in self.sentencias if s.startswith(prefijo)])


class CacheTest(unittest.TestCase):
    def setUp(self):
        datBBDD.reiniciar_cache()
        self.addCleanup(datBBDD.reiniciar_cache)
        df = pd.DataFrame({'organo': [], 'tipe': [], 'ID': []})
        mock.patch.object(datBBDD, '_get_df_organos', return_value=df).start()
        self.id_bdns = mock.patch.object(datBBDD, 'get_id_organo_bdns',
                                         return_value=None).start()
        self.addCleanup(mock.patch.stopall)

    def test_carga_en_tres_sentencias(self):
        db = DbFalsa()
        datBBDD.buscar_o_insertar_catalogo(db, 'sector', 'A', 'Agricultura')
        datBBDD.buscar_o_insertar_catalogo(db, 'sector', 'B', 'Industria')
        cargas = [s for s, _ in db.sentencias if 'FROM organos ORDER BY id' in s
                  or s.startswith('SELECT tipo, codigo, id') or 'scoring_config' in s]
        self.assertEqual(len(cargas), 3)

    def test_organo_nuevo_repetido_se_inserta_una_vez(self):
        db = DbFalsa()
        ids = [datBBDD.buscar_organo_id(db, 'ESTADO', 'MINISTERIO X', 'DG Y') for _ in range(10)]
        self.assertEqual(db.contar('INSERT INTO organos'), 1)
        self.assertEqual(db.contar('SELECT id, id_bdns_nivel3 FROM organos'), 1)
        self.assertEqual(set(ids), {100})
        # id_bdns_nivel3 sin resolver: se intentó al insertar y no se reintenta.
        self.assertEqual(self.id_bdns.call_count, 1)

    def test_ya_cargados_no_consultan(self):
        db = DbFalsa(organos=[(7, 'ESTADO', None, None, 55)],
                     catalogos=[('sector', 'A', 3), ('region', 'ES70', 4)])
        datBBDD.buscar_organo_id(db, 'ESTADO', None, None)     # carga la caché
        n = len(db.sentencias)
        for _ in range(5):
            self.assertEqual(datBBDD.buscar_organo_id(db, 'ESTADO', None, ''), 7)
            self.assertEqual(datBBDD.buscar_o_insertar_catalogo(db, 'sector', 'A', 'x'), 3)
            self.assertEqual(datBBDD.buscar_o_insertar_catalogo(db, 'region', 'ES70', 'x'), 4)
        self.assertEqual(len(db.sentencias), n)
        self.id_bdns.assert_not_called()

    def test_catalogo_nuevo_se_inserta_una_vez(self):
        db = DbFalsa()
        for _ in range(3):
            self.assertEqual(datBBDD.buscar_o_insertar_catalogo(db, 'objetivo', 'X', 'X'), 500)
        self.assertEqual(db.contar('INSERT INTO catalogo_items'), 1)
        sql = [s for s, _ in db.sentencias if s.startswith('INSERT INTO catalogo_items')][0]
        self.assertIn('ON CONFLICT (tipo, codigo) DO NOTHING RETURNING id', sql)

    def test_insert_de_catalogo_sin_fila_lee_con_select(self):
        db = DbFalsa(catalogo_sin_fila=True)
        self.assertEqual(datBBDD.buscar_o_insertar_catalogo(db, 'sector', 7, 'Pesca'), 999)
        self.assertEqual(db.contar('SELECT id FROM catalogo_items'), 1)
        datBBDD.buscar_o_insertar_catalogo(db, 'sector', '7', 'Pesca')
        self.assertEqual(db.contar('SELECT id FROM catalogo_items'), 1)   # ya en caché

    def test_organo_creado_por_otra_tarea_no_se_duplica(self):
        db = DbFalsa()
        datBBDD.buscar_organo_id(db, 'A', None, None)          # carga la caché vacía
        db.organos.append([42, 'B', 'C', None, 9])             # otra tarea lo crea
        self.assertEqual(datBBDD.buscar_organo_id(db, 'B', 'C', None), 42)
        self.assertEqual(db.contar('INSERT INTO organos'), 1)  # solo el de 'A'

    def test_id_bdns_null_se_reintenta_una_vez_por_ejecucion(self):
        db = DbFalsa(organos=[(7, 'ESTADO', 'M', 'D', None)])
        self.id_bdns.return_value = 1234
        for _ in range(3):
            datBBDD.buscar_organo_id(db, 'ESTADO', 'M', 'D')
        self.assertEqual(self.id_bdns.call_count, 1)
        self.assertEqual(db.contar('UPDATE organos'), 1)

    def test_id_bdns_null_sin_resolver_no_se_reintenta(self):
        db = DbFalsa(organos=[(7, 'ESTADO', 'M', 'D', None)])
        for _ in range(3):
            datBBDD.buscar_organo_id(db, 'ESTADO', 'M', 'D')
        self.assertEqual(self.id_bdns.call_count, 1)
        self.assertEqual(db.contar('UPDATE organos'), 0)

    def test_configuracion_leida_una_vez(self):
        db = DbFalsa()
        cache = datBBDD._get_cache(db)
        self.assertEqual((cache.pesos, cache.umbrales), ({'v1': 2.0}, {'azul': 90}))
        datBBDD._get_cache(db)
        self.assertEqual(db.contar('SELECT pesos, umbrales FROM scoring_config'), 1)


if __name__ == '__main__':
    unittest.main()
