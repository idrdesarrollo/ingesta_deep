import unittest

from keywords import preprocesado_texto as pre

CASTELLANO = ("El plazo de presentación de las solicitudes para los beneficiarios será de un "
              "mes y las ayudas se concederán por la consejería con cargo al presupuesto del "
              "ejercicio. ") * 12
CATALAN = ("Els beneficiaris de les ajudes han de presentar la sol·licitud amb la "
           "documentació per a la convocatòria i els requisits dels programes. ") * 12
EUSKERA = ("Laguntza hauen onuradunak enpresa txikiak eta ertainak dira eta eskaera epearen "
           "barruan aurkeztu behar da. Diru-laguntzaren zenbatekoa zehaztuta dago. ") * 15
GALLEGO = ("As axudas destínanse ás empresas do sector e non poderán solicitalas as entidades "
           "das administracións, coa documentación dos proxectos. ") * 12


def doc(id_, nombre, chunks, url=None):
    return {"id": id_, "nombre": nombre, "url": url, "chunks": chunks}


class TestFormulariosYDuplicados(unittest.TestCase):
    def test_nombres_del_analisis(self):
        docs = [
            {"id": 1, "nombre": "2026_Anexo II_Declaración responsable empresa Pyme Global.pdf", "url": "u1"},
            {"id": 2, "nombre": "2026_CONVOCATORIA_CHINA INTERNATIONAL.pdf", "url": "u2"},
            {"id": 3, "nombre": "2026_Anexo I_Tipologia Gastos Elegibles y Justificación empresa beneficiaria.pdf", "url": "u3"},
            {"id": 4, "nombre": "IG300J-C_formulario.pdf", "url": "u4"},
            {"id": 5, "nombre": "Anexo I Modelo de solicitud.pdf", "url": "u5"},
            {"id": 6, "nombre": "eskaera-orria.pdf", "url": "u6"},
        ]
        self.assertEqual([d["id"] for d in pre.documentos_relevantes(docs)], [2, 3])

    def test_duplicados_por_nombre_y_url(self):
        docs = [
            {"id": 1, "nombre": "CONVOCATORIA_AJUTS_SOCIALS_URGENCIA_2026.pdf", "url": "a"},
            {"id": 2, "nombre": "CONVOCATORIA_AJUTS_SOCIALS_URGENCIA_2026.pdf", "url": "b"},
            {"id": 3, "nombre": "Otro nombre.pdf", "url": "a"},
            {"id": 4, "nombre": "Bases.pdf", "url": None},
        ]
        self.assertEqual([d["id"] for d in pre.documentos_relevantes(docs)], [1, 4])


class TestIdioma(unittest.TestCase):
    def test_idiomas(self):
        self.assertEqual(pre.detectar_idioma(CASTELLANO), "castellano")
        self.assertEqual(pre.detectar_idioma(CATALAN), "catalan")
        self.assertEqual(pre.detectar_idioma(EUSKERA), "euskera")
        self.assertEqual(pre.detectar_idioma(GALLEGO), "gallego")

    def test_corto_es_mixto(self):
        self.assertEqual(pre.detectar_idioma("Primero. Beneficiarios: las pymes."), "mixto")

    def test_mezcla_es_mixto(self):
        self.assertEqual(pre.detectar_idioma(CASTELLANO + CATALAN), "mixto")

    def test_pareja_castellano_catalan(self):
        prep = pre.preparar_texto([
            doc(1, "Document BDNS (castellà).PDF", [CASTELLANO]),
            doc(2, "Document BDNS (català).PDF", [CATALAN]),
        ], 240_000)
        self.assertEqual(prep.documentos_usados, [1])
        self.assertNotIn("beneficiaris", prep.texto)
        self.assertNotIn(pre.ALERTA_SIN_CASTELLANO, prep.alertas)

    def test_solo_euskera(self):
        prep = pre.preparar_texto([doc(1, "Oinarriak.pdf", [EUSKERA])], 240_000)
        self.assertEqual(prep.documentos_usados, [1])
        self.assertIn(pre.ALERTA_SIN_CASTELLANO, prep.alertas)


class TestUnion(unittest.TestCase):
    def test_solape_real(self):
        solape = "19 Artículo 10. Compatibilidad y complementariedad"
        piezas = pre.unir_chunks([f"Texto previo de las bases {solape}",
                                  f"{solape} de las ayudas con otras."])
        unido = "".join(piezas)
        self.assertEqual(unido.count(solape), 1)
        self.assertTrue(unido.endswith("de las ayudas con otras."))

    def test_sin_solape(self):
        self.assertEqual("".join(pre.unir_chunks(["Primero.", "Segundo."])), "Primero. Segundo.")

    def test_solape_corto_no_se_recorta(self):
        unido = "".join(pre.unir_chunks(["fin de las ayudas.", "ayudas. Siguiente"]))
        self.assertEqual(unido, "fin de las ayudas. ayudas. Siguiente")


class TestLimpieza(unittest.TestCase):
    def test_indice_y_preambulo(self):
        indice = " ".join(f"Artículo {n}. Apartado {n} . . . . . . . . {n + 2}" for n in range(1, 7))
        texto = (f"ÍNDICE {indice} PREÁMBULO El Gobierno aprueba estas bases por motivos "
                 "diversos. Artículo 1. Objeto. Estas bases regulan las ayudas.")
        prep = pre.preparar_texto([doc(1, "RD.pdf", [texto])], 240_000)
        cuerpo = prep.texto.split("\n", 1)[1]
        self.assertTrue(cuerpo.startswith("Artículo 1. Objeto. Estas bases"), cuerpo)
        self.assertNotIn(". . . .", cuerpo)
        self.assertNotIn("PREÁMBULO", cuerpo)

    def test_cabecera_boletin(self):
        texto = ("Artículo 1. Objeto. Las ayudas se conceden BOLETÍN OFICIAL DEL ESTADO "
                 "LEGISLACIÓN CONSOLIDADA Página 38 en régimen de concurrencia.")
        cuerpo = pre.preparar_texto([doc(1, "b.pdf", [texto])], 240_000).texto
        self.assertNotIn("BOLETÍN", cuerpo)
        self.assertNotIn("Página 38", cuerpo)
        self.assertIn("se conceden en régimen de concurrencia", cuerpo)

    def test_extracto_sin_articulado(self):
        texto = "Primero. Beneficiarios. Pymes de Murcia. Segundo. Cuantía hasta 3.000 euros."
        cuerpo = pre.preparar_texto([doc(1, "e.pdf", [texto])], 240_000).texto
        self.assertTrue(cuerpo.endswith(texto))

    def test_sin_encabezado_se_conserva_todo(self):
        texto = "Extracto de la convocatoria. Beneficiarios: autónomos."
        self.assertIn(texto, pre.preparar_texto([doc(1, "e.pdf", [texto])], 240_000).texto)


class TestTope(unittest.TestCase):
    def setUp(self):
        relleno = [f"Párrafo {i}. El programa de cooperación cultural con otros países "
                   f"fomenta el intercambio artístico y la difusión de obras escénicas "
                   f"en festivales internacionales de música y teatro. " * 3
                   for i in range(30)]
        self.beneficiarios = ("Artículo 5. Beneficiarios. Podrán ser beneficiarias las pyme que "
                              "cumplan los requisitos; la cuantía y el importe máximo, el plazo "
                              "de solicitud y la compatibilidad con minimis se indican aquí.")
        self.chunks = relleno[:20] + [self.beneficiarios] + relleno[20:]

    def test_dentro_del_tope(self):
        prep = pre.preparar_texto([doc(1, "b.pdf", self.chunks)], 240_000)
        self.assertFalse(prep.seleccionado)
        self.assertNotIn(pre.ALERTA_SELECCION, prep.alertas)
        self.assertIn("Párrafo 0.", prep.texto)

    def test_supera_el_tope(self):
        tope = 2_000
        prep = pre.preparar_texto([doc(1, "b.pdf", self.chunks)], tope)
        self.assertTrue(prep.seleccionado)
        self.assertIn(pre.ALERTA_SELECCION, prep.alertas)
        self.assertLessEqual(len(prep.texto), tope)
        self.assertIn(self.beneficiarios, prep.texto)
        posiciones = [prep.texto.find(f"Párrafo {i}.") for i in range(30)]
        presentes = [p for p in posiciones if p >= 0]
        self.assertEqual(presentes, sorted(presentes))

    def test_hash_estable(self):
        self.assertEqual(pre.hash_texto({"a": 1, "b": [2]}, "x"),
                         pre.hash_texto({"b": [2], "a": 1}, "x"))
        self.assertNotEqual(pre.hash_texto({"a": 1}, "x"), pre.hash_texto({"a": 1}, "y"))


if __name__ == "__main__":
    unittest.main()
