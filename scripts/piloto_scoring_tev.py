"""
Piloto: puntuar V1, V4, V5, V6, V7 y V8 con un modelo local de decisión
(Ollama, por defecto `tev1:4b`) y compararlo con el motor de reglas.

Solo lectura en la base de datos: no escribe en ninguna tabla ni cambia el
esquema. V2, V3 y V9 se quedan con el valor de reglas (salen de campos BDNS
estructurados). El score y el nivel del modelo se calculan con la misma
fórmula que el motor (`scorer._calcular_score`), el `pesos_snapshot` de la
fila y los umbrales activos, para que la comparación sea solo de criterios.

El modelo devuelve una letra (A-E = nota 1-5). La confianza es la
probabilidad de esa letra, normalizada sobre A-E a partir de los logprobs.

Uso:
    python scripts/piloto_scoring_tev.py [--n 100] [--semilla piloto]
        [--modelo tev1:4b] [--ollama-url http://localhost:11434]
    python scripts/piloto_scoring_tev.py --evaluar <csv con nivel_analista>

Salida: output/piloto_scoring_tev/piloto_<fecha>.csv, con una columna
`nivel_analista` vacía para que un analista la rellene y luego --evaluar.
"""

import argparse
import csv
import json
import math
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import mean

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from keywords import scorer  # noqa: E402  (requiere el sys.path.insert)

RAIZ = Path(__file__).resolve().parent.parent
DIR_SALIDA = RAIZ / "output" / "piloto_scoring_tev"

NIVELES = ("azul", "oportunidad", "revisar", "descartar")
LETRAS = "ABCDE"                    # A=1 ... E=5
MAX_CARACTERES_ESTADO = 12_000      # ~4k tokens: cabe en NUM_CTX con la tarea
NUM_CTX = 8192                      # el Modelfile de tev1:4b trae 2050, insuficiente
CONFIANZA_BAJA = 0.6

# Rúbricas A-E con la semántica de keywords/scorer.py (E = 5 = mejor oportunidad).
CRITERIOS = {
    "v1_tramitacion_estandarizada": (
        "¿Qué grado de estandarización tiene la tramitación de los expedientes de esta convocatoria?",
        [
            "Nulo: cada expediente requiere un análisis único (proyectos de I+D, memoria técnica a medida).",
            "Bajo: proyectos con memoria y evaluación técnica individual; mucha variación entre expedientes.",
            "Medio: formulario común más documentación propia; valoración con criterios sencillos.",
            "Alto: casi todos los expedientes siguen el mismo flujo con requisitos objetivos y documentación tipo.",
            "Total: bono, cheque o ayuda de importe fijo; el mismo flujo para el 100% de los expedientes.",
        ],
    ),
    "v4_intermediarios": (
        "¿Qué fuerza tiene el canal intermediario que agrupa a los beneficiarios potenciales?",
        [
            "Ninguno: beneficiarios dispersos, sin entidades que los agrupen.",
            "Débil: existen asociaciones pero poco representativas o sin contacto activo.",
            "Medio: unas pocas entidades (cámaras, federaciones, colegios, gremios) con base de contactos activa.",
            "Fuerte: una confederación o red con acceso a miles de beneficiarios.",
            "Excelente: entidades colaboradoras o agentes acreditados que canalizan más de la mitad "
            "de los beneficiarios (p. ej. Kit Digital).",
        ],
    ),
    "v5_presupuesto_recurrente": (
        "¿Qué longevidad y estabilidad tiene el programa que financia esta convocatoria?",
        [
            "Puntual: ayuda excepcional o extraordinaria, sin continuidad esperable.",
            "Baja: convocatoria anual pequeña o local sin indicios de continuidad.",
            "Media: programa plurianual de 3-4 años o convocatoria anual consolidada.",
            "Alta: fondos europeos con periodo definido de 4-7 años (FEDER, FSE+, FEADER 2021-2027, Interreg).",
            "Estructural: programa de más de 7 años, gran dotación y renovación habitual.",
        ],
    ),
    "v6_cultura_gestion": (
        "¿Cuánta experiencia gestionando subvenciones tienen los beneficiarios? "
        "(menos experiencia = mejor oportunidad para una consultora)",
        [
            "Muy alta: grandes empresas con departamento de ayudas, centros de I+D, startups tecnológicas.",
            "Alta: sectores habituados a pedir ayudas o instrumentos financieros sofisticados (préstamos, garantías).",
            "Media: pymes y autónomos en general.",
            "Baja: ONG, fundaciones, asociaciones y pequeñas entidades sin estructura administrativa.",
            "Muy baja: ciudadanos particulares y familias sin experiencia en ayudas públicas.",
        ],
    ),
    "v7_req_tecnicos": (
        "¿Qué nivel de requisitos técnicos exige (certificaciones, titulaciones, experiencia, homologaciones)?",
        [
            "Muy exigentes: varias certificaciones, titulaciones, experiencia acreditada u homologaciones.",
            "Exigentes: requisitos técnicos significativos que muchos solicitantes no cumplen.",
            "Moderados: algún requisito técnico concreto (una certificación o experiencia mínima).",
            "Leves: requisitos sobre todo administrativos, con algún matiz técnico menor.",
            "Ninguno: solo requisitos administrativos (estar al corriente de obligaciones, etc.).",
        ],
    ),
    "v8_plazo_cobro": (
        "¿Cuánto tiempo pasa desde la solicitud hasta que el beneficiario cobra?",
        [
            "Más de 18 meses: pago tras ejecutar y justificar proyectos plurianuales.",
            "12-18 meses: pago tras justificación previa o en varias anualidades.",
            "6-12 meses: pago tras la justificación habitual.",
            "3-6 meses: pago a la resolución o con justificación posterior.",
            "Menos de 3 meses: pago anticipado antes de ejecutar.",
        ],
    ),
}

# Secciones de la ficha estandarizada que informan a estos criterios, por
# relevancia: si el truncado corta algo, que sea lo del final.
SECCIONES_FICHA = (
    "pago", "procedimiento_concesion", "criterios_elegibilidad", "beneficiarios",
    "tipo_ayuda", "instrumento", "finalidad", "presupuesto", "cuantia", "plazos",
    "justificacion_requerida", "documentacion", "presentacion", "normativa",
)


# =============================================================================
# PROMPT Y RESPUESTA (funciones puras)
# =============================================================================

def construir_estado(conv: dict, ficha: dict | None) -> str:
    """Texto de la convocatoria que ve el modelo, truncado a MAX_CARACTERES_ESTADO."""
    partes = [
        f"Descripción: {conv['descripcion']}",
        f"Bases reguladoras: {conv.get('bases_reguladoras') or 'sin dato'}",
        f"Tipo de convocatoria: {conv.get('tipo_convocatoria') or 'sin dato'}",
        f"Presupuesto total: {conv.get('presupuesto_total') or 'sin dato'}",
        f"Instrumentos: {', '.join(conv.get('instrumentos') or []) or 'sin dato'}",
        f"Beneficiarios: {', '.join(conv.get('beneficiarios') or []) or 'sin dato'}",
    ]
    if ficha:
        extracto = {k: ficha[k] for k in SECCIONES_FICHA if ficha.get(k) not in (None, "", [], {})}
        partes.append("Ficha estandarizada: " + json.dumps(
            extracto, ensure_ascii=False, separators=(",", ":"), default=str))
    return "\n".join(partes)[:MAX_CARACTERES_ESTADO]


def construir_prompt(estado: str, pregunta: str, opciones: list[str]) -> str:
    """El estado va primero: es igual para los 6 criterios de una convocatoria
    y Ollama reutiliza su caché de prompt entre esas llamadas."""
    lineas = [f"State:\n{estado}", "", f"Task: {pregunta}", "Options:"]
    lineas += [f"{letra}. {texto}" for letra, texto in zip(LETRAS, opciones)]
    return "\n".join(lineas)


def probabilidades(respuesta: dict) -> dict:
    """{letra: prob} normalizada sobre A-E con los top_logprobs del primer token."""
    tokens = respuesta.get("logprobs") or []
    if not tokens:
        return {}
    probs = Counter()
    for alt in tokens[0].get("top_logprobs") or []:
        letra = alt["token"].strip()
        if letra in LETRAS:
            probs[letra] += math.exp(alt["logprob"])
    total = sum(probs.values())
    return {k: v / total for k, v in probs.items()} if total else {}


def interpretar(respuesta: dict) -> tuple[int, float]:
    """(nota 1-5, confianza). ValueError si el modelo no responde una letra A-E."""
    texto = (respuesta.get("response") or "").strip()
    if len(texto) != 1 or texto not in LETRAS:
        raise ValueError(f"respuesta no válida: {respuesta.get('response')!r}")
    return LETRAS.index(texto) + 1, round(probabilidades(respuesta).get(texto, 0.0), 3)


# =============================================================================
# PUNTUACIÓN
# =============================================================================

def preguntar_ollama(url: str, modelo: str, prompt: str) -> dict:
    resp = requests.post(f"{url}/api/generate", timeout=300, json={
        "model": modelo, "prompt": prompt, "stream": False, "think": False,
        "logprobs": True, "top_logprobs": 5,
        "options": {"temperature": 0, "num_predict": 1, "num_ctx": NUM_CTX},
    })
    resp.raise_for_status()
    return resp.json()


def puntuar(conv: dict, umbrales: dict, preguntar) -> dict:
    """Fila del CSV: criterios de reglas y del modelo, score y nivel de ambos.

    `preguntar(prompt) -> respuesta de Ollama`. Propaga los errores de red y
    de respuesta inválida para que el llamador omita la convocatoria entera.
    """
    pesos = conv["pesos_snapshot"]
    if isinstance(pesos, str):
        pesos = json.loads(pesos)
    estado = construir_estado(conv, conv.get("ficha"))

    fila = {
        "id": conv["id"], "codigo_bdns": conv["codigo_bdns"],
        "titulo": conv["descripcion"][:200], "tiene_ficha": conv.get("ficha") is not None,
        "v9_estado": conv["v9_estado"],
    }
    criterios_tev = {}
    for clave in scorer.PESOS_DEFAULT:
        fila[f"{clave}_regla"] = conv[clave]
        if clave not in CRITERIOS:
            criterios_tev[clave] = conv[clave]
            continue
        pregunta, opciones = CRITERIOS[clave]
        nota, confianza = interpretar(preguntar(construir_prompt(estado, pregunta, opciones)))
        criterios_tev[clave] = nota
        fila[f"{clave}_tev"] = nota
        fila[f"{clave}_confianza"] = confianza

    tev = scorer._calcular_score(criterios_tev, pesos, umbrales)
    fila.update({
        "score_pct_regla": float(conv["score_pct"]), "nivel_regla": conv["nivel_asignado"],
        "score_pct_tev": tev["score_pct"], "nivel_tev": tev["nivel"],
        "confianza_min": min(fila[f"{c}_confianza"] for c in CRITERIOS),
        "nivel_analista": "",
    })
    return fila


def puntuar_muestra(muestra: list[dict], umbrales: dict, preguntar) -> list[dict]:
    """Puntúa cada convocatoria; un fallo omite esa convocatoria y sigue."""
    resultados = []
    for i, conv in enumerate(muestra, 1):
        prefijo = f"[{i}/{len(muestra)}] {conv['codigo_bdns']}:"
        try:
            fila = puntuar(conv, umbrales, preguntar)
        except (requests.RequestException, ValueError) as e:
            print(f"{prefijo} ERROR {e}")
            continue
        resultados.append(fila)
        print(f"{prefijo} regla {fila['nivel_regla']} {fila['score_pct_regla']} -> "
              f"tev {fila['nivel_tev']} {fila['score_pct_tev']}")
    return resultados


# =============================================================================
# MUESTRA (solo lectura)
# =============================================================================

# Dentro de cada nivel, primero las que tienen ficha `ok` y luego en orden
# pseudoaleatorio fijado por la semilla. Ordenar por (rn, nivel) y cortar en n
# reparte por turnos: los niveles escasos aportan todo lo que tienen.
SQL_MUESTRA = """
SELECT * FROM (
    SELECT c.id, c.codigo_bdns, c.descripcion, c.bases_reguladoras, c.tipo_convocatoria,
           c.presupuesto_total,
           (SELECT array_agg(ci.nombre ORDER BY ci.nombre) FROM catalogo_items ci
             WHERE ci.id = ANY(c.instrumentos_ids))  AS instrumentos,
           (SELECT array_agg(ci.nombre ORDER BY ci.nombre) FROM catalogo_items ci
             WHERE ci.id = ANY(c.beneficiarios_ids)) AS beneficiarios,
           s.v1_tramitacion_estandarizada, s.v2_volumen, s.v3_cuantia, s.v4_intermediarios,
           s.v5_presupuesto_recurrente, s.v6_cultura_gestion, s.v7_req_tecnicos,
           s.v8_plazo_cobro, s.v9_historial, s.v9_estado,
           s.score_pct, s.nivel_asignado, s.pesos_snapshot,
           e.datos AS ficha,
           row_number() OVER (
               PARTITION BY s.nivel_asignado
               ORDER BY (e.datos IS NOT NULL) DESC, md5(c.id::text || %s), c.id
           ) AS rn
    FROM scoring_results s
    JOIN convocatorias c ON c.id = s.convocatoria_id
    LEFT JOIN convocatoria_estandarizacion e
           ON e.convocatoria_id = c.id AND e.estado = 'ok'
    WHERE s.es_vigente
) t
WHERE rn <= %s
ORDER BY rn, nivel_asignado
LIMIT %s
"""


def cargar_muestra(db, n: int, semilla: str) -> list[dict]:
    return [dict(f) for f in db.query(SQL_MUESTRA, data=(semilla, n, n))]


# =============================================================================
# SALIDA
# =============================================================================

def escribir_csv(filas: list[dict], ruta: Path) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with open(ruta, "w", newline="", encoding="utf-8-sig") as f:
        escritor = csv.DictWriter(f, fieldnames=list(filas[0]), delimiter=";")
        escritor.writeheader()
        escritor.writerows(filas)


def resumen(filas: list[dict], n_muestra: int) -> str:
    """Cuánto discrimina cada criterio (reglas vs modelo) y reparto de niveles."""
    lineas = [f"Puntuadas {len(filas)} de {n_muestra} "
              f"({sum(_es_cierto(f['tiene_ficha']) for f in filas)} con ficha estandarizada)", "",
              f"{'criterio':32} {'reglas 1/2/3/4/5':20} {'tev 1/2/3/4/5':20} conf. media"]
    for c in CRITERIOS:
        regla = Counter(int(f[f"{c}_regla"]) for f in filas)
        tev = Counter(int(f[f"{c}_tev"]) for f in filas)
        conf = mean(float(f[f"{c}_confianza"]) for f in filas)
        lineas.append(f"{c:32} {_reparto(regla):20} {_reparto(tev):20} {conf:.2f}")
    lineas += ["", f"{'nivel':12} {'reglas':>7} {'tev':>7}"]
    for nivel in NIVELES:
        lineas.append(f"{nivel:12} {sum(f['nivel_regla'] == nivel for f in filas):>7} "
                      f"{sum(f['nivel_tev'] == nivel for f in filas):>7}")
    baja = sum(float(f["confianza_min"]) < CONFIANZA_BAJA for f in filas)
    lineas.append(f"\nCon algún criterio de confianza < {CONFIANZA_BAJA}: {baja} de {len(filas)}")
    return "\n".join(lineas)


def _reparto(conteo: Counter) -> str:
    return "/".join(str(conteo.get(v, 0)) for v in range(1, 6))


def _es_cierto(valor) -> bool:
    """`tiene_ficha` es bool al puntuar y texto ('True'/'False') al leer el CSV."""
    return valor is True or str(valor).strip().lower() == "true"


# =============================================================================
# EVALUACIÓN CONTRA EL ANALISTA
# =============================================================================

def evaluar(filas: list[dict]) -> str:
    """Acierto de nivel de reglas y del modelo contra `nivel_analista`."""
    etiquetadas = [f for f in filas if (f.get("nivel_analista") or "").strip()]
    if not etiquetadas:
        raise SystemExit("No hay filas con nivel_analista relleno.")
    invalidas = [f["codigo_bdns"] for f in etiquetadas if f["nivel_analista"].strip() not in NIVELES]
    if invalidas:
        raise SystemExit(f"nivel_analista debe ser uno de {', '.join(NIVELES)}. Revisa: {invalidas}")

    def analista(f):
        return f["nivel_analista"].strip()

    def acierto(subset, columna):
        if not subset:
            return "-"
        ok = sum(f[columna] == analista(f) for f in subset)
        return f"{ok}/{len(subset)} ({ok / len(subset):.0%})"

    confiadas = [f for f in etiquetadas if float(f["confianza_min"]) >= CONFIANZA_BAJA]
    lineas = [
        f"Etiquetadas: {len(etiquetadas)}",
        f"Acierto reglas: {acierto(etiquetadas, 'nivel_regla')}",
        f"Acierto tev:    {acierto(etiquetadas, 'nivel_tev')}",
        f"Acierto tev con confianza >= {CONFIANZA_BAJA}: {acierto(confiadas, 'nivel_tev')}",
        "", "Errores (analista -> predicho):",
    ]
    for columna in ("nivel_regla", "nivel_tev"):
        errores = Counter((analista(f), f[columna]) for f in etiquetadas if f[columna] != analista(f))
        detalle = ", ".join(f"{a}->{p}: {k}" for (a, p), k in errores.most_common()) or "ninguno"
        lineas.append(f"  {columna}: {detalle}")
    return "\n".join(lineas)


# =============================================================================
# CLI
# =============================================================================

def ejecutar(n: int, semilla: str, modelo: str, url: str) -> Path:
    from keywords.db import conectar  # solo al puntuar: --evaluar no necesita BD

    db = conectar()
    try:
        _, umbrales = scorer.cargar_config_activa(db)
        muestra = cargar_muestra(db, n, semilla)
    finally:
        db.close()

    resultados = puntuar_muestra(muestra, umbrales, lambda p: preguntar_ollama(url, modelo, p))
    if not resultados:
        raise SystemExit("Ninguna convocatoria se pudo puntuar; no se escribe CSV.")
    salida = DIR_SALIDA / f"piloto_{datetime.now():%Y%m%d_%H%M%S}.csv"
    escribir_csv(resultados, salida)
    print()
    print(resumen(resultados, len(muestra)))
    print(f"\nCSV: {salida}")
    return salida


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Piloto de scoring con un modelo local de decisión (Ollama) frente a reglas.")
    parser.add_argument("--n", type=int, default=100, help="convocatorias de la muestra (por defecto 100)")
    parser.add_argument("--semilla", default="piloto", help="fija la muestra (por defecto 'piloto')")
    parser.add_argument("--modelo", default="tev1:4b", help="modelo de Ollama (por defecto tev1:4b)")
    parser.add_argument("--ollama-url", default="http://localhost:11434",
                        help="servidor Ollama (por defecto http://localhost:11434)")
    parser.add_argument("--evaluar", type=Path, metavar="CSV",
                        help="evaluar un CSV del piloto con nivel_analista relleno (sin BD ni Ollama)")
    args = parser.parse_args(argv)

    if args.evaluar:
        with open(args.evaluar, newline="", encoding="utf-8-sig") as f:
            print(evaluar(list(csv.DictReader(f, delimiter=";"))))
        return
    if args.n < 1:
        parser.error("--n debe ser >= 1")
    ejecutar(args.n, args.semilla, args.modelo, args.ollama_url.rstrip("/"))


if __name__ == "__main__":
    main()
