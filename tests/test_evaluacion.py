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
            validar_ficha(json.loads((caso / "esperado.json").read_text(encoding="utf-8")))


class TestScript(unittest.TestCase):
    def test_simulado_sin_base_ni_clave(self):
        entorno = {k: v for k, v in os.environ.items()
                   if not k.startswith("DB_") and k != "OPENROUTER_API_KEY"}
        with tempfile.TemporaryDirectory() as d:
            conjunto = Path(d) / "conjunto"
            shutil.copytree(SINTETICO, conjunto)
            (conjunto / "999999").mkdir()                # sin esperado.json
            shutil.copy(SINTETICO / "900001" / "entrada.json", conjunto / "999999")
            salida = Path(d) / "informe"
            with mock.patch.dict(os.environ, entorno, clear=True), \
                    mock.patch.object(ev.llm_estandarizador, "entorno_con_dotenv",
                                      lambda: dict(os.environ)):
                codigo = ev.main(["--conjunto", str(conjunto), "--proveedor", "simulado",
                                  "--salida", str(salida)])
            self.assertEqual(codigo, 0)
            informe = json.loads((salida / "informe.json").read_text(encoding="utf-8"))
            self.assertTrue((salida / "informe.md").exists())

        self.assertEqual(informe["casos_evaluados"], 3)
        self.assertEqual(informe["incompletos"], ["999999"])
        self.assertEqual(set(informe["acierto_escalares"]), set(ev.ESCALARES))
        self.assertEqual(set(informe["listas"]), set(ev.LISTAS))
        for clave in ("citas_verificadas_pct", "tokens_entrada", "tokens_salida", "coste_total",
                      "latencia_media_s", "latencia_p95_s", "casos"):
            self.assertIn(clave, informe)
        # El simulado añade gran_empresa en 900002 (PYME + gran empresa en BDNS)
        tipos = next(c for c in informe["casos"] if c["caso"] == "900002")["diferencias"]
        self.assertIn("gran_empresa", tipos["beneficiarios.tipos"]["sobrantes"])
        self.assertLess(informe["listas"]["beneficiarios.tipos"]["precision"], 1)


if __name__ == "__main__":
    unittest.main()
