"""Estandarización manual de convocatorias con un LLM (ficha JSON v1).

Tarea aparte de la ingesta, sin horario programado: lee documento_chunks,
llama al LLM y escribe solo en convocatoria_estandarizacion.

Uso:
    python estandarizarConvocatorias.py --codigo 931851 --prueba
    python estandarizarConvocatorias.py --pendientes [--limite 20] [--forzar] [--prueba]
    [--fecha-analisis AAAA-MM-DD]   fecha del estado a fecha de análisis (defecto: hoy)

--prueba no escribe en la base: deja output/estandarizacion/<codigo_bdns>/
entrada.json y ficha.json. Siempre se escribe output/estandarizacion/resumen.json.
Configuración: variables de entorno o .env (ver .env.example).
"""
import argparse
import functools
import json
import sys
from dataclasses import asdict
from pathlib import Path

from keywords import estandarizacion, llm_estandarizador

DIR_SALIDA = Path(__file__).resolve().parent / "output" / "estandarizacion"


def leer_argumentos(argv=None) -> dict:
    parser = argparse.ArgumentParser(description="Estandarizar convocatorias con un LLM")
    modo = parser.add_mutually_exclusive_group(required=True)
    modo.add_argument("--codigo", help="código BDNS de una convocatoria")
    modo.add_argument("--pendientes", action="store_true",
                      help="pendientes abiertas para PYME o gran empresa con nivel de scoring "
                           "en ESTANDARIZACION_NIVELES (defecto: azul,oportunidad)")
    parser.add_argument("--limite", type=int, default=estandarizacion.LIMITE_DEFECTO,
                        help="máximo de convocatorias enviadas al LLM (1-1000, defecto 20)")
    parser.add_argument("--forzar", action="store_true",
                        help="procesa aunque no esté pendiente")
    parser.add_argument("--prueba", action="store_true",
                        help="no escribe en la base; deja entrada.json y ficha.json en output/")
    parser.add_argument("--fecha-analisis", metavar="AAAA-MM-DD",
                        help="fecha para el estado y los días restantes (defecto: hoy)")
    args = parser.parse_args(argv)
    return {"modo": "pendientes" if args.pendientes else "una",
            "codigo_bdns": args.codigo, "limite": args.limite,
            "forzar": args.forzar, "prueba": args.prueba,
            "fecha_analisis": args.fecha_analisis}


def main(argv=None) -> int:
    try:
        config = llm_estandarizador.cargar_config(llm_estandarizador.entorno_con_dotenv())
        opciones = estandarizacion.validar_opciones(leer_argumentos(argv))
    except (llm_estandarizador.ConfigInvalida, estandarizacion.OpcionesInvalidas) as e:
        print(f"Error de configuración u opciones: {e}", file=sys.stderr)
        return 2

    from keywords.db import conectar  # después de validar: sin conexión si falla
    db = conectar()
    try:
        resumen = estandarizacion.ejecutar(
            db, opciones,
            llm=functools.partial(llm_estandarizador.estandarizar, config),
            tope=config.max_caracteres,
            niveles=config.niveles,
            dir_salida=DIR_SALIDA,
        )
    except (estandarizacion.TablaFaltante, estandarizacion.OpcionesInvalidas) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    finally:
        db.close()

    print(json.dumps(asdict(resumen), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
