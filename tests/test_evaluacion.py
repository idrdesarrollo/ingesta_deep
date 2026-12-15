import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parent.parent
SINTETICO = RAIZ / "tests" / "evaluacion" / "estandarizacion_sintetico"
sys.path.insert(0, str(RAIZ / "scripts"))

import evaluar_estandarizacion as ev  # noqa: E402
from keywords.ficha_estandarizada import validar_ficha  # noqa: E402


class TestConjuntoSintetico(unittest.TestCase):
    def test_al_menos_tres_casos_validos(self):
        casos = [p for p in SINTETICO.iterdir() if p.is_dir()]
        self.assertGreaterEqual(len(casos), 3)
        for caso in casos:
            ficha = validar_ficha(json.loads((caso / "esperado.json").read_text(encoding="utf-8")))
            self.assertEqual(ficha["schema_version"], "2.0")
            entrada = json.loads((caso / "entrada.json").read_text(encoding="utf-8"))
            self.assertEqual(entrada["fecha_analisis"], ficha["fecha_analisis"])


class TestScript(unittest.TestCase):
    def ejecutar(self, conjunto: Path, salida: Path) -> dict:
        entorno = {k: v for k, v in os.environ.items()
                   if not k.startswith("DB_") and k != "OPENROUTER_API_KEY"}
        with mock.patch.dict(os.environ, entorno, clear=True), \
                mock.patch.object(ev.llm_estandarizador, "entorno_con_dotenv",
                                  lambda: dict(os.environ)):
            codigo = ev.main(["--conjunto", str(conjunto), "--proveedor", "simulado",
                              "--salida", str(salida)])
        self.assertEqual(codigo, 0)
        return json.loads((salida / "informe.json").read_text(encoding="utf-8"))

    def test_simulado_sin_base_ni_clave(self):
        with tempfile.TemporaryDirectory() as d:
            conjunto = Path(d) / "conjunto"
            shutil.copytree(SINTETICO, conjunto)
            (conjunto / "999999").mkdir()                # sin esperado.json
            shutil.copy(SINTETICO / "900001" / "entrada.json", conjunto / "999999")
            (conjunto / "999998").mkdir()                # esperado.json con el esquema v1
            shutil.copy(SINTETICO / "900001" / "entrada.json", conjunto / "999998")
            (conjunto / "999998" / "esperado.json").write_text(json.dumps(
                {"convocatoria": {"codigo_bdns": "999998", "titulo": "v1", "linea": None},
                 "elegibilidad": []}), encoding="utf-8")
            salida = Path(d) / "informe"
            informe = self.ejecutar(conjunto, salida)
            repetido = self.ejecutar(conjunto, salida)
            markdown = (salida / "informe.md").read_text(encoding="utf-8")

        self.assertEqual(informe["casos_evaluados"], 3)
        self.assertEqual(informe["incompletos"], ["999999"])
        self.assertEqual([c["caso"] for c in informe["invalidos"]], ["999998"])
        self.assertIn("inválidos", markdown)
        self.assertEqual(set(informe["acierto_escalares"]), set(ev.ESCALARES))
        self.assertEqual(set(informe["listas"]), set(ev.LISTAS))
        for clave in ("citas_verificadas_pct", "tokens_entrada", "tokens_salida", "coste_total",
                      "latencia_media_s", "latencia_p95_s", "casos"):
            self.assertIn(clave, informe)
        # Estado reproducible: se calcula con la fecha de entrada.json, no con la de hoy
        self.assertEqual(informe["acierto_escalares"]["plazos.estado_a_fecha_analisis"], 1)
        self.assertEqual(informe["acierto_escalares"], repetido["acierto_escalares"])
        # El simulado añade "autonomo" en 900002 (persona jurídica en el esperado)
        diferencias = next(c for c in informe["casos"] if c["caso"] == "900002")["diferencias"]
        self.assertIn("autonomo", diferencias["beneficiarios.tipos"]["sobrantes"])
        self.assertLess(informe["listas"]["beneficiarios.tipos"]["precision"], 1)


if __name__ == "__main__":
    unittest.main()
