"""
Evaluación de la estandarización campo a campo contra un golden set.

Sin base de datos: cada caso es una carpeta <codigo_bdns>/ con entrada.json
(el que deja `estandarizarConvocatorias.py --prueba`) y esperado.json (la
ficha revisada por una persona). Los casos sin esperado.json se listan como
incompletos, y los que no validan contra la ficha vigente (o no traen
fecha_analisis), como inválidos. Cada caso se evalúa con la fecha de análisis
de su entrada.json, así que el estado a fecha es reproducible.

Uso:
    python scripts/evaluar_estandarizacion.py --conjunto <dir>
        [--proveedor openrouter|simulado] [--modelo <id>]

Informe: output/evaluacion_estandarizacion/informe.json e informe.md.
"""

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from statistics import mean

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from keywords import llm_estandarizador  # noqa: E402  (requiere el sys.path.insert)
from keywords.ficha_estandarizada import finalizar_ficha, validar_ficha  # noqa: E402

RAIZ = Path(__file__).resolve().parent.parent
DIR_INFORME = RAIZ / "output" / "evaluacion_estandarizacion"

ESCALARES = [
    "organo_convocante.nivel", "organo_convocante.tipo_administracion", "instrumento",
    "procedimiento_concesion.tipo", "compatibilidad.regimen", "beneficiarios.tipo_persona",
    "cuantia.tipo_calculo", "presupuesto.total", "cuantia.importe_minimo_por_beneficiario",
    "cuantia.importe_maximo_por_beneficiario", "cuantia.porcentaje_maximo",
    "plazos.solicitud_inicio", "plazos.solicitud_fin", "plazos.estado_a_fecha_analisis",
]
LISTAS = {
    "beneficiarios.tipos": lambda f: f["beneficiarios"]["tipos"],
    "ambito_geografico.ccaa": lambda f: [t["codigo_ine"] for t in f["ambito_geografico"]["ccaa"]],
    "ambito_geografico.provincias":
        lambda f: [t["codigo_ine"] for t in f["ambito_geografico"]["provincias"]],
    "sectores_cnae.incluidos": lambda f: f["sectores_cnae"]["incluidos"],
    "sectores_cnae.excluidos": lambda f: f["sectores_cnae"]["excluidos"],
    "sector": lambda f: f["sector"],
    "lineas": lambda f: [linea["codigo"] for linea in f["lineas"]],
    "criterios_elegibilidad": lambda f: [
        json.dumps([r["campo"], r["operador"], r["valor"], r["obligatorio"]],
                   ensure_ascii=False, sort_keys=True)
        for r in f["criterios_elegibilidad"]
    ],
}


def _valor(ficha: dict, ruta: str):
    for parte in ruta.split("."):
        ficha = ficha[parte]
    return ficha


def _p95(valores: list[float]) -> float:
    if not valores:
        return 0.0
    orden = sorted(valores)
    return orden[min(len(orden) - 1, round(0.95 * (len(orden) - 1)))]


def evaluar(conjunto: Path, config: llm_estandarizador.Config) -> dict:
    escalares = {c: {"aciertos": 0, "total": 0} for c in ESCALARES}
    listas = {c: {"tp": 0, "fp": 0, "fn": 0} for c in LISTAS}
    casos, incompletos, invalidos, errores, latencias = [], [], [], [], []
    citas_total = citas_ok = 0
    tokens_entrada = tokens_salida = 0
    coste = 0.0

    for carpeta in sorted(p for p in conjunto.iterdir() if p.is_dir()):
        if not (carpeta / "esperado.json").exists() or not (carpeta / "entrada.json").exists():
            incompletos.append(carpeta.name)
            continue
        entrada = json.loads((carpeta / "entrada.json").read_text(encoding="utf-8"))
        try:
            fecha_analisis = date.fromisoformat(entrada["fecha_analisis"])
            esperado = validar_ficha(
                json.loads((carpeta / "esperado.json").read_text(encoding="utf-8")))
        except (KeyError, ValueError) as e:  # ValidationError es un ValueError
            invalidos.append({"caso": carpeta.name, "motivo": str(e)[:300]})
            continue
        r = llm_estandarizador.estandarizar(
            config, entrada["hechos"], entrada["texto"], entrada.get("seleccionado", False),
            fecha_analisis)
        tokens_entrada += r.tokens_entrada
        tokens_salida += r.tokens_salida
        coste += r.coste
        latencias.append(r.latencia_s)
        caso = {"caso": carpeta.name, "tokens_entrada": r.tokens_entrada,
                "tokens_salida": r.tokens_salida, "coste": r.coste,
                "latencia_s": r.latencia_s, "diferencias": {}}
        casos.append(caso)
        if r.ficha is None:
            errores.append({"caso": carpeta.name, "error": r.error})
            caso["error"] = r.error
            continue
        obtenido, _ = finalizar_ficha(r.ficha, entrada["texto"], entrada.get("alertas", []),
                                      fecha_analisis)

        for campo in ESCALARES:
            esp, obt = _valor(esperado, campo), _valor(obtenido, campo)
            escalares[campo]["total"] += 1
            if esp == obt:
                escalares[campo]["aciertos"] += 1
            else:
                caso["diferencias"][campo] = {"esperado": esp, "obtenido": obt}
        for campo, extraer in LISTAS.items():
            esp, obt = set(extraer(esperado)), set(extraer(obtenido))
            listas[campo]["tp"] += len(esp & obt)
            listas[campo]["fp"] += len(obt - esp)
            listas[campo]["fn"] += len(esp - obt)
            if esp != obt:
                caso["diferencias"][campo] = {"sobrantes": sorted(obt - esp),
                                              "faltantes": sorted(esp - obt)}
        for regla in obtenido["criterios_elegibilidad"]:
            citas_total += 1
            citas_ok += bool(regla["cita_verificada"])

    def ratio(a, b):
        return round(a / b, 4) if b else None

    return {
        "proveedor": config.proveedor,
        "modelo": "simulado" if config.proveedor == "simulado" else config.modelo,
        "casos_evaluados": len(casos),
        "incompletos": incompletos,
        "invalidos": invalidos,
        "errores": errores,
        "acierto_escalares": {c: ratio(v["aciertos"], v["total"]) for c, v in escalares.items()},
        "listas": {c: {"precision": ratio(v["tp"], v["tp"] + v["fp"]),
                       "recall": ratio(v["tp"], v["tp"] + v["fn"])}
                   for c, v in listas.items()},
        "citas_verificadas_pct": ratio(100 * citas_ok, citas_total),
        "tokens_entrada": tokens_entrada,
        "tokens_salida": tokens_salida,
        "coste_total": round(coste, 6),
        "latencia_media_s": round(mean(latencias), 3) if latencias else None,
        "latencia_p95_s": _p95(latencias),
        "casos": casos,
    }


def informe_markdown(informe: dict) -> str:
    lineas = [
        "# Evaluación de la estandarización", "",
        f"- Proveedor: `{informe['proveedor']}` · modelo: `{informe['modelo']}`",
        f"- Casos evaluados: {informe['casos_evaluados']} · incompletos: "
        f"{len(informe['incompletos'])} · inválidos: {len(informe['invalidos'])} · "
        f"errores: {len(informe['errores'])}",
        f"- Citas verificadas: {informe['citas_verificadas_pct']} %",
        f"- Tokens: {informe['tokens_entrada']} + {informe['tokens_salida']} · "
        f"coste: {informe['coste_total']} $",
        f"- Latencia media: {informe['latencia_media_s']} s · p95: {informe['latencia_p95_s']} s",
        "", "## Acierto de escalares", "", "| Campo | Acierto |", "|---|---|",
    ]
    lineas += [f"| {c} | {v} |" for c, v in informe["acierto_escalares"].items()]
    lineas += ["", "## Listas", "", "| Campo | Precisión | Recall |", "|---|---|---|"]
    lineas += [f"| {c} | {v['precision']} | {v['recall']} |"
               for c, v in informe["listas"].items()]
    lineas += ["", "## Casos con diferencias", ""]
    for caso in informe["casos"]:
        if caso["diferencias"] or caso.get("error"):
            lineas.append(f"### {caso['caso']}")
            if caso.get("error"):
                lineas.append(f"- error: {caso['error']}")
            for campo, dif in caso["diferencias"].items():
                lineas.append(f"- `{campo}`: `{json.dumps(dif, ensure_ascii=False)}`")
            lineas.append("")
    if informe["incompletos"]:
        lineas += ["## Casos incompletos (sin esperado.json)", ""]
        lineas += [f"- {c}" for c in informe["incompletos"]]
    if informe["invalidos"]:
        lineas += ["", "## Casos inválidos (esperado.json o fecha_analisis no válidos)", ""]
        lineas += [f"- {c['caso']}: {c['motivo']}" for c in informe["invalidos"]]
    return "\n".join(lineas) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--conjunto", required=True, type=Path)
    parser.add_argument("--proveedor", choices=llm_estandarizador.PROVEEDORES)
    parser.add_argument("--modelo")
    parser.add_argument("--salida", type=Path, default=DIR_INFORME)
    args = parser.parse_args(argv)

    entorno = llm_estandarizador.entorno_con_dotenv()
    if args.proveedor:
        entorno["LLM_PROVEEDOR"] = args.proveedor
    if args.modelo:
        entorno["LLM_MODELO"] = args.modelo
    try:
        config = llm_estandarizador.cargar_config(entorno)
    except llm_estandarizador.ConfigInvalida as e:
        print(f"Error de configuración: {e}", file=sys.stderr)
        return 2

    informe = evaluar(args.conjunto, config)
    args.salida.mkdir(parents=True, exist_ok=True)
    (args.salida / "informe.json").write_text(
        json.dumps(informe, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.salida / "informe.md").write_text(informe_markdown(informe), encoding="utf-8")
    print(f"Informe en {args.salida}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
