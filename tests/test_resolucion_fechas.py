"""keywords/resolucion_fechas.py: fechas de solicitud a partir del texto libre de BDNS."""
import unittest
from datetime import date, datetime

from keywords.resolucion_fechas import resolver_fechas

RECEPCION = datetime(2026, 11, 11)
HOY = datetime(2026, 11, 12)


def resolver(text_fin=None, text_inicio=None, recepcion=RECEPCION, ahora=HOY, **bdns):
    dat = {'textInicio': text_inicio, 'textFin': text_fin, 'descripcion': 'Ayudas al comercio'}
    dat.update(bdns)
    return resolver_fechas(dat, recepcion, ahora=ahora)


def dia(valor):
    return valor.date() if valor else None


def fin(text_fin, **kw):
    return dia(resolver(text_fin, **kw)['fechaFin'])


class OrigenTest(unittest.TestCase):
    """Requisito «Origen de cada fecha»: la fecha de BDNS manda; solo se calcula la que falta."""

    def origen(self, r):
        return (dia(r['fechaInicio']), r['inicioOrigen'], dia(r['fechaFin']), r['finOrigen'])

    def test_las_dos_de_bdns(self):
        r = resolver('Hasta el 31/12/2026', text_inicio='Día siguiente a la publicación',
                     fechaInicioSolicitud='2026-11-12', fechaFinSolicitud='2026-12-01')
        self.assertEqual(self.origen(r), (date(2026, 11, 12), 'bdns', date(2026, 12, 1), 'bdns'))

    def test_solo_el_inicio_de_bdns(self):
        r = resolver('15 días hábiles', fechaInicioSolicitud='2026-11-20')
        self.assertEqual(self.origen(r), (date(2026, 11, 20), 'bdns', date(2026, 12, 11), 'calculada'))

    def test_solo_el_fin_de_bdns(self):
        r = resolver('15 días hábiles', text_inicio='Día siguiente a la publicación en el DOE',
                     fechaFinSolicitud='2026-12-01')
        self.assertEqual(self.origen(r), (date(2026, 11, 12), 'calculada', date(2026, 12, 1), 'bdns'))

    def test_fecha_escrita_en_el_texto(self):
        r = resolver('Hasta el 31/12/2026 o hasta agotar el presupuesto',
                     text_inicio='Desde el 15 de noviembre de 2026')
        self.assertEqual(self.origen(r), (date(2026, 11, 15), 'texto', date(2026, 12, 31), 'texto'))

    def test_sin_fecha(self):
        r = resolver('Hasta agotar el crédito disponible', text_inicio='NO PROCEDE')
        self.assertEqual(self.origen(r), (None, None, None, None))


class FechaDeBdnsTest(unittest.TestCase):
    def test_la_fecha_de_bdns_manda_sobre_el_texto(self):
        r = resolver('15 días hábiles desde la publicación', fechaFinSolicitud='2026-12-01',
                     fechaInicioSolicitud='2026-11-15', text_inicio='Día siguiente a la publicación')
        self.assertEqual((dia(r['fechaInicio']), dia(r['fechaFin'])), (date(2026, 11, 15), date(2026, 12, 1)))
        self.assertEqual((r['inicioOrigen'], r['finOrigen']), ('bdns', 'bdns'))

    def test_textos_sin_plazo_o_de_otro_hecho(self):
        for texto in ('NO PROCEDE', 'SIN PLAZO DE PRESENTACION DE SOLICITUDES', 'N/A', 'Firma convenio',
                      'Ayudas al comercio', ''):
            with self.subTest(texto=texto):
                self.assertIsNone(fin(texto))


class FechaExplicitaTest(unittest.TestCase):
    def test_formatos(self):
        casos = {'31/12/2026': date(2026, 12, 31),
                 'Hasta el 30-12-2026 o hasta completar las plazas': date(2026, 12, 30),
                 '15 de octubre de 2026': date(2026, 10, 15),
                 '30 de novembre de 2026': date(2026, 11, 30)}
        for texto, esperada in casos.items():
            with self.subTest(texto=texto):
                self.assertEqual(fin(texto), esperada)


class PlazoRelativoTest(unittest.TestCase):
    def test_dias_habiles_desde_la_publicacion(self):
        self.assertEqual(fin('10 días hábiles desde la publicación'), date(2026, 11, 25))

    def test_dias_naturales_desde_la_publicacion(self):
        self.assertEqual(fin('20 días naturales desde la publicación'), date(2026, 12, 1))

    def test_un_mes_desde_la_publicacion(self):
        self.assertEqual(fin('Un mes desde la publicación'), date(2026, 12, 11))

    def test_inicio_dia_siguiente(self):
        r = resolver(text_inicio='Día siguiente a la publicación en el DOE')
        self.assertEqual(dia(r['fechaInicio']), date(2026, 11, 12))
        self.assertEqual(r['inicioOrigen'], 'calculada')


class EstadoTest(unittest.TestCase):
    def estado(self, **kw):
        return resolver(**kw)['estadoVigencia']

    def test_pendiente(self):
        self.assertEqual(self.estado(fechaInicioSolicitud='2026-11-20', fechaFinSolicitud='2026-12-20'),
                         'Pendiente')

    def test_abierta_el_ultimo_dia(self):
        self.assertEqual(self.estado(fechaFinSolicitud='2026-11-12', ahora=datetime(2026, 11, 12, 18)),
                         'Abierta')

    def test_cerrada(self):
        self.assertEqual(self.estado(fechaFinSolicitud='2026-11-11'), 'Cerrada')

    def test_indefinida(self):
        self.assertEqual(self.estado(abierto=True), 'Indefinida')

    def test_sin_datos(self):
        self.assertEqual(self.estado(text_fin='Según convocatoria'), 'SinDatos')


class DuracionTest(unittest.TestCase):
    """Requisito «Duraciones en cifras, en letra y mixtas»."""

    def test_formas(self):
        casos = {
            'QUINCE días hábiles desde el siguiente a la publicación en BOP': date(2026, 12, 2),
            'Cinco (5) días hábiles desde la publicación en el BOB': date(2026, 11, 18),
            "20 dies hàbils a comptar des de l'endemà de la publicació de la convocatòria al BOPB":
                date(2026, 12, 9),
            'Vinte días naturais desde a publicación no BOP': date(2026, 12, 1),
            'Diez días (10) naturales a contar desde el día siguiente al de la publicación del extracto en BOE':
                date(2026, 11, 21),
            '10 ( diez) hábiles de la publicación en el BOP': date(2026, 11, 25),
            'veinticinco días naturales desde la publicación': date(2026, 12, 6),
            'vint-i-cinc dies naturals des de la publicació': date(2026, 12, 6),
            'A LOS 10 HÁBILES SIGUIENTES DE SU PUBLICACIÓN': date(2026, 11, 25),
        }
        for texto, esperada in casos.items():
            with self.subTest(texto=texto):
                self.assertEqual(fin(texto), esperada)

    def test_meses_y_anos(self):
        self.assertEqual(fin('Un mes a contar desde el día siguiente a la publicación',
                             recepcion=datetime(2026, 10, 31)), date(2026, 11, 30))
        self.assertEqual(fin('02 Mesos'), date(2027, 1, 11))
        self.assertEqual(fin('Un año desde la publicación de la convocatoria en el DOE'),
                         date(2027, 11, 11))

    def test_falsos_positivos(self):
        for texto in ('Según convocatoria', '10', 'Durante los días días naturales siguientes'):
            with self.subTest(texto=texto):
                self.assertIsNone(fin(texto))
        # «un» de «un plazo» no es un número: manda «quince días».
        self.assertEqual(fin('Habrá un plazo de quince días naturales desde la publicación'),
                         date(2026, 11, 26))


class OrdinalTest(unittest.TestCase):
    def test_ordinales(self):
        casos = {
            'Décimo día hábil contado a partir del día siguiente a la publicación del extracto de convocatoria':
                date(2026, 11, 25),
            '15º día hábil desde la publicación del extracto de la convocatoria en BOP': date(2026, 12, 2),
            'Vigésimo día natural a contar desde el día siguiente a su publicación en el B.O.P. de Burgos.':
                date(2026, 12, 1),
            'décimo quinto día hábil siguiente a la publicación': date(2026, 12, 2),
            "Desè dia hàbil a partir de l'endemà de la darrera de les publicacions al Butlletí Oficial":
                date(2026, 11, 25),
        }
        for texto, esperada in casos.items():
            with self.subTest(texto=texto):
                self.assertEqual(fin(texto), esperada)


class ReferenciaTest(unittest.TestCase):
    """Requisito «Desde cuándo se cuenta la duración»."""

    def test_desde_el_inicio(self):
        self.assertEqual(fin('Treinta días hábiles desde el inicio', fechaInicioSolicitud='2026-11-12'),
                         date(2026, 12, 24))
        self.assertIsNone(fin('Treinta días hábiles desde el inicio'))

    def test_sin_referencia_con_inicio(self):
        r = resolver('15 días hábiles', text_inicio='Día siguiente a la publicación en el DOE')
        self.assertEqual((dia(r['fechaInicio']), dia(r['fechaFin'])), (date(2026, 11, 12), date(2026, 12, 3)))

    def test_sin_referencia_sin_inicio(self):
        self.assertEqual(fin('Quince (15) días naturales'), date(2026, 11, 26))

    def test_otro_hecho(self):
        self.assertIsNone(fin('10 días hábiles desde la notificación de la resolución'))
        self.assertIsNone(fin('Hasta un máximo de dos meses desde el alta en la Seguridad Social '
                              'del último alumno trabajador'))
        self.assertIsNone(fin('Un mes a partir de su incorporación a la empresa'))

    def test_desde_el_comienzo_del_plazo(self):
        self.assertEqual(fin('Finalizará transcurrido un mes desde el comienzo del plazo de presentación',
                             fechaInicioSolicitud='2027-01-31'), date(2027, 2, 28))

    def test_hecho_antes_de_la_duracion_no_cuenta(self):
        self.assertEqual(fin('FINALIZADOS LOS 20 DIAS NATURALES CONTADOS A PARTIR DEL DÍA SIGUIENTE A '
                             'LA PUBLICACIÓN EN EL BOP'), date(2026, 12, 1))


class InicioTest(unittest.TestCase):
    def inicio(self, texto):
        return dia(resolver(text_inicio=texto)['fechaInicio'])

    def test_espera(self):
        self.assertEqual(self.inicio('A las 09:00h, transcurridos 5 días hábiles desde el día siguiente '
                                     'a la publicación en el DOGV'), date(2026, 11, 18))
        self.assertEqual(self.inicio('UN DIA DESPUES DE LA FECHA DE PUBLICACION EN EL BOPB'),
                         date(2026, 11, 12))

    def test_plazo_completo_en_el_inicio(self):
        self.assertEqual(self.inicio('10 días hábiles a partir del día siguiente a su publicación en BOP'),
                         date(2026, 11, 12))
        self.assertIsNone(self.inicio('15 DÍAS HABILES A PARTIR DE LA PUBLICACIÓN EN EL BOPA'))


class DiaSiguienteTest(unittest.TestCase):
    def test_con_duracion_no_es_el_fin(self):
        self.assertEqual(fin('10 días hábiles a contar desde el día siguiente al de la publicación en el BORM'),
                         date(2026, 11, 25))
        self.assertIsNone(fin('15 días hábiles desde el día siguiente a la notificación'))

    def test_sin_duracion_sigue_igual(self):
        self.assertEqual(fin('A partir del día siguiente al de la publicación'), date(2026, 11, 12))


class FechaExplicitaNuevaTest(unittest.TestCase):
    def test_formatos_nuevos(self):
        casos = {'2026-10-02 00:00:00': date(2026, 10, 2),
                 '2026-06-25': date(2026, 6, 25),
                 '1 de outubro de 2026': date(2026, 10, 1),
                 '30 de setiembre de 2026': date(2026, 9, 30),
                 "15 d'octubre de 2026": date(2026, 10, 15),
                 'Hasta el 31/12/2026 o hasta agotar el presupuesto consignado en la convocatoria':
                     date(2026, 12, 31),
                 'A las 14:00h del 15 de junio de 2026, o hasta agotar presupuesto.': date(2026, 6, 15)}
        for texto, esperada in casos.items():
            with self.subTest(texto=texto):
                self.assertEqual(fin(texto), esperada)

    def test_imposibles_y_hechos_sin_fecha(self):
        for texto in ('Hasta 31 de septiembre de 2026', '18/0/2026', '10/19/2026',
                      'Hasta agotar el crédito disponible en la partida presupuestaria'):
            with self.subTest(texto=texto):
                self.assertIsNone(fin(texto))


class EstadoPlazoEnLetraTest(unittest.TestCase):
    def test_recibida_ayer_sigue_abierta(self):
        r = resolver('QUINCE días hábiles desde el siguiente a la publicación en BOP')
        self.assertEqual(r['estadoVigencia'], 'Abierta')
        self.assertEqual(r['finOrigen'], 'calculada')


class TextosRealesTest(unittest.TestCase):
    """Textos tal cual están en la base (recepción 2026-11-11)."""
    CASOS = [
        ("20 dies hàbils a comptar des de l'endemà de la publicació de la convocatòria al BOPB",
         date(2026, 12, 9)),
        ('QUINCE (15) DÍAS HÁBILES contados desde el día siguiente de su publicación en el Boletín Oficial',
         date(2026, 12, 2)),
        ('Diez días (10) naturales a contar desde el día siguiente al de la publicación del extracto en BOE',
         date(2026, 11, 21)),
        ('A LOS DIEZ DÍAS HÁBILES', date(2026, 11, 25)),
        ('15 Dies Hàbils', date(2026, 12, 2)),
        ('01 Mesos', date(2026, 12, 11)),
        ('Décimo día hábil contado a partir del día siguiente a la publicación del extracto de convocatoria',
         date(2026, 11, 25)),
        ('Desè dia hàbil a partir de l`endemà de la darrera de les publicacion al Butlleti Oficial de la '
         'Província', date(2026, 11, 25)),
        ('20 días hábiles posteriores a la publicación del extracto en el BOC', date(2026, 12, 9)),
        ('Un año desde la publicación de la convocatoria en el DOE', date(2027, 11, 11)),
        ('El plazo para la presentación de solicitudes será de quince (15) días hábiles', date(2026, 12, 2)),
        ('Hasta quince días hábiles después de su publicación', date(2026, 12, 2)),
        ('DIEZ DÍAS TRAS PUBLICACIÓN EN BOP', date(2026, 11, 21)),
        ('1 MES DESDE EL DIA SIGUIENTE A LA PUBLICACION DEL EXTRACTO DE LA CONVOCATORIA EN EL BOCM',
         date(2026, 12, 11)),
        ('Transcurrido UN (1) MES a partir del día siguiente a la publicación de la convocatoria en el B.O.P.',
         date(2026, 12, 11)),
        ('10 días hábiles desde la notificación de la resolución', None),
    ]

    def test_textos(self):
        for texto, esperada in self.CASOS:
            with self.subTest(texto=texto):
                self.assertEqual(fin(texto), esperada)


if __name__ == '__main__':
    unittest.main()
