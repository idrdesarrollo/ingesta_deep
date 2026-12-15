"""Tareas Robocorp del robot de convocatorias (las de robot.yaml).

Cada tarea ejecuta un script del robot en un proceso aparte, con el Python del
entorno rcc (sys.executable). Así funcionaba ejecutar_ingesta.bat en la versión
sin Robocorp, y así los scripts son los mismos en las dos versiones. La salida
del script se copia línea a línea al log de la tarea.

Credenciales: el secreto VAULT_SECRETO del Vault de Control Room. Cada una de
sus claves se pasa al script como variable de entorno con el mismo nombre que
tendría en .env (DB_*, OPENROUTER_API_KEY, LLM_*, PLATAFORMA_DB_*...). Las
variables del entorno mandan sobre .env (keywords/db.py y
llm_estandarizador.entorno_con_dotenv()): un .env olvidado en la carpeta no
pisa el Vault. Lo que no esté en el Vault lo toma el script de .env si existe,
o su valor por defecto. Si no se puede leer el Vault, la tarea falla.

Código de salida distinto de 0 → la tarea falla y el proceso completo se para.
Los scripts devuelven 0 con [AVISO] cuando un servicio no responde (Ollama,
OpenRouter): lo pendiente se recoge en la siguiente ejecución.

Los límites por ejecución viven aquí (antes, en ejecutar_ingesta.bat).
"""
import functools
import os
import shutil
import subprocess
import sys
from pathlib import Path

from robocorp import vault, workitems
from robocorp.tasks import task

RAIZ = Path(__file__).resolve().parent
VAULT_SECRETO = "oceano_azul"

# Reprocesar errores: máximo de convocatorias por ejecución (las de error más antiguo).
LIMITE_REPROCESO = 200
# Actualizar informacion: máximo de convocatorias que revisa en BDNS por ejecución
# (primero las del grupo diario; 0,5 s entre peticiones). Medido el 2026-11-24:
# ~1,9 s por convocatoria cambiada y ~1 s sin cambios; 2000 son ~35 min.
LIMITE_REVISION = 2000
# Clasificar bloques: máximo de fragmentos que clasifica el LLM por ejecución
# (~3,8 por segundo en la RTX 4060: 10000 son unos 45 min).
LIMITE_BLOQUES = 10000
# Clasificar bloques: solo fragmentos con id mayor que este (0 = todos).
BLOQUES_DESDE_ID = 0
# Resumir convocatorias: solo las que entraron en la base (created_at) desde esta
# fecha. Es el día anterior al despliegue y NO se cambia: las anteriores no se
# resumen nunca.
RESUMEN_DESDE = "2026-11-11"
# Resumir convocatorias: máximo enviado al LLM por ejecución, sumando las pasadas de
# cambios, objetivo y nuevas (~0,0012 $ cada una: 1000 son ~1,2 $ como mucho).
LIMITE_RESUMEN = 1000
# Estandarizar convocatorias: máximo enviado al LLM por ejecución (cada una tiene coste).
LIMITE_ESTANDARIZACION = 20
# RETIRADO (2026-12-14, la plataforma IDR asigna el procedimiento): máximo que
# enviaba sugerirProcedimiento.py a Jev por ejecución.
# LIMITE_PROCEDIMIENTOS = 2000


@functools.lru_cache(maxsize=None)
def _secretos() -> dict:
    """Claves del secreto VAULT_SECRETO como {nombre: texto}. Se lee una vez."""
    try:
        secreto = vault.get_secret(VAULT_SECRETO)
    except Exception as e:
        raise RuntimeError(
            f"No se pudo leer el secreto {VAULT_SECRETO!r} del Vault ({type(e).__name__}: {e}). "
            f"Crea en Control Room un secreto con ese nombre y las claves de .env.example "
            f"(DB_NAME, DB_USER, DB_PASSWORD, DB_HOST, DB_PORT, OPENROUTER_API_KEY...).") from e
    return {k: str(secreto[k]) for k in secreto.keys() if secreto[k] is not None}


def _ejecutar(*comando, vault_=True) -> None:
    """Ejecuta `comando` en RAIZ y copia su salida al log. RuntimeError si
    termina con código distinto de 0."""
    entorno = {**os.environ, **(_secretos() if vault_ else {}), "PYTHONUTF8": "1"}
    linea_comando = " ".join(map(str, comando))
    print(f"$ {linea_comando}", flush=True)
    with subprocess.Popen([str(c) for c in comando], cwd=RAIZ, env=entorno,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace") as proceso:
        for linea in proceso.stdout:
            print(linea, end="", flush=True)
    if proceso.returncode != 0:
        raise RuntimeError(f"Código de salida {proceso.returncode}: {linea_comando}")


def _python(script: str, *args) -> None:
    _ejecutar(sys.executable, script, *args)


# ── Pasos del proceso diario, en orden ──────────────────────────────────────

def _conv_recientes():
    """Convocatorias desde la última guardada (-2 días) hasta hoy."""
    _python("convRecientes.py")


def _reprocesar_errores():
    """Después de la carga y antes del resto: lo reprocesado pasa por los pasos siguientes."""
    _python("reprocesarErrores.py", "--limite", LIMITE_REPROCESO)


def _update_info():
    """Antes de updateConvoca: lo que cambie en BDNS (fechas) entra en el recálculo de vigencia."""
    _python("updateInfo.py", "--limite", LIMITE_REVISION)


def _update_convoca():
    _python("updateConvoca.py")


def _resolver_historial():
    _python("resolverHistorial.py")


def _ingesta_documentos():
    """Documentos -> documento_chunks en docker con GPU (ingest_documentos.py).
    docker-compose.yml toma las DB_* del entorno, que trae el Vault."""
    if not shutil.which("docker"):
        raise RuntimeError("No se encuentra docker: instala o arranca Docker Desktop.")
    if subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        raise RuntimeError("Docker no responde: arranca Docker Desktop.")
    _ejecutar("docker", "compose", "-f", RAIZ / "docker-compose.yml", "run", "--rm", "ingesta")


def _clasificar_bloques():
    """Después de la ingesta: comparte la GPU con ella. Necesita Ollama encendido
    (si no responde, avisa y termina con 0)."""
    _python("clasificarBloques.py", "--pasada", "diaria", "--desde-id", BLOQUES_DESDE_ID,
            "--limite", LIMITE_BLOQUES)


def _resumir_convocatorias():
    """Después de clasificarBloques: usa los bloques de los fragmentos."""
    _python("resumirConvocatorias.py", "--desde", RESUMEN_DESDE, "--limite", LIMITE_RESUMEN)


# RETIRADO (2026-12-14): la plataforma IDR asigna el procedimiento al hacer el matching.
# Para volver a activarlo: quitar los comentarios de esta función, de
# LIMITE_PROCEDIMIENTOS, de su línea en PASOS y de su tarea (aquí y en robot.yaml),
# añadir las PLATAFORMA_DB_* al Vault y volver a aplicar la migración 018.
# def _sugerir_procedimiento():
#     _python("sugerirProcedimiento.py", "--limite", LIMITE_PROCEDIMIENTOS)


def _estandarizar_convocatorias():
    _python("estandarizarConvocatorias.py", "--pendientes", "--limite", LIMITE_ESTANDARIZACION)


PASOS = (
    ("convRecientes", _conv_recientes),
    ("reprocesarErrores", _reprocesar_errores),
    ("updateInfo", _update_info),
    ("updateConvoca", _update_convoca),
    ("resolverHistorial", _resolver_historial),
    ("Docker ingesta de documentos", _ingesta_documentos),
    ("clasificarBloques", _clasificar_bloques),
    ("resumirConvocatorias", _resumir_convocatorias),
    # ("sugerirProcedimiento", _sugerir_procedimiento),   # RETIRADO (2026-12-14)
    ("estandarizarConvocatorias", _estandarizar_convocatorias),
)


# ── Tareas de robot.yaml ────────────────────────────────────────────────────

@task
def proceso_completo():
    """Proceso diario completo, en orden. Si un paso falla, no ejecuta los siguientes."""
    for n, (nombre, paso) in enumerate(PASOS, 1):
        print(f"\n----- {n}/{len(PASOS)} {nombre} -----", flush=True)
        paso()


@task
def conv_recientes():
    _conv_recientes()


@task
def convocatorias_todas():
    """Todas las convocatorias de BDNS (carga inicial)."""
    _python("convocatorias.py")


@task
def convocatorias_fecha():
    """Convocatorias recibidas en un rango. El work item de entrada trae
    {"desde": "dd/mm/aaaa", "hasta": "dd/mm/aaaa"}."""
    datos = workitems.inputs.current.payload or {}
    if not datos.get("desde") or not datos.get("hasta"):
        raise ValueError('El work item debe traer {"desde": "dd/mm/aaaa", "hasta": "dd/mm/aaaa"}')
    _python("convocatoriasFecha.py", "--desde", datos["desde"], "--hasta", datos["hasta"])


@task
def reprocesar_errores():
    _reprocesar_errores()


@task
def update_info():
    _update_info()


@task
def update_convoca():
    _update_convoca()


@task
def resolver_historial():
    _resolver_historial()


@task
def ingesta_documentos():
    _ingesta_documentos()


@task
def clasificar_bloques():
    _clasificar_bloques()


@task
def resumir_convocatorias():
    _resumir_convocatorias()


# @task                                    # RETIRADO (2026-12-14)
# def sugerir_procedimiento():
#     _sugerir_procedimiento()


@task
def estandarizar_convocatorias():
    _estandarizar_convocatorias()


@task
def tests():
    """Batería de tests en el entorno rcc. No usa el Vault ni la base."""
    _ejecutar(sys.executable, "-m", "unittest", "discover", "tests", vault_=False)
