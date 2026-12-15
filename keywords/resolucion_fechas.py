"""Resolución de fechas de solicitud a partir de texto libre (textInicio/textFin
de la API BDNS), en español, catalán y gallego.

Sin dependencias de Robocorp ni de la base de datos: solo `re`, `unicodedata`
y `datetime`, para poder probar los patrones con casos reales de la API sin
tocar la BD.

Cuando BDNS no da la fecha, el texto se prueba en este orden:
1. nulo («No procede», «Sin plazo»…) o igual a la descripción: sin fecha;
2. fecha explícita («31/12/2026», «2026-10-02», «1 de outubro de 2026»);
3. otro hecho sin fecha (firma del convenio, aprobación del presupuesto…): sin fecha;
4. duración u ordinal («15 días hábiles…», «Quince (15) días», «décimo día»),
   contada desde la base que diga su referencia (_referencia);
5. «día siguiente a la publicación», solo si no hubo duración.

Las duraciones se reconocen en un solo sitio (_duracion): para admitir una
palabra o una forma nueva se extienden sus tablas, no se añade otra regex.
"""
import re
import unicodedata
from collections import namedtuple
from datetime import datetime, timedelta


def _norm(texto) -> str:
    """Minúsculas, sin tildes ni diacríticos y con los espacios colapsados.
    NFKD convierte también «º» y «ª» en «o» y «a» («15º día» → «15o dia»)."""
    t = unicodedata.normalize('NFKD', str(texto or ''))
    t = ''.join(c for c in t if not unicodedata.combining(c))
    return re.sub(r'\s+', ' ', t.lower()).strip()


# ── Meses (castellano, catalán y gallego), ya normalizados ────────────────────
_MESES = {
    'enero': 1, 'febrero': 2, 'marzo': 3, 'abril': 4, 'mayo': 5, 'junio': 6,
    'julio': 7, 'agosto': 8, 'septiembre': 9, 'setiembre': 9, 'octubre': 10,
    'noviembre': 11, 'diciembre': 12,
    'gener': 1, 'febrer': 2, 'marc': 3, 'maig': 5, 'juny': 6, 'juliol': 7,
    'agost': 8, 'setembre': 9, 'novembre': 11, 'desembre': 12,
    'xaneiro': 1, 'febreiro': 2, 'maio': 5, 'xuno': 6, 'xullo': 7,
    'setembro': 9, 'outubro': 10, 'novembro': 11, 'decembro': 12,
}
_MES = '|'.join(sorted(_MESES, key=len, reverse=True))

# ── Clasificación de textInicio / textFin (sobre el texto original) ───────────
_RE_NULA = re.compile(
    r'(?i)^(no\s*(existe|hay|tiene|procede|aplica|disponible|se\s*establece|'
    r'se\s*requiere|se\s*contempl|precisa|implica|hay\s*p)|noexiste|'
    r'sin\s*(plazo|fecha|periodo|solicitud|determinar|definir)|'
    r'n[/.]?a\.?|nominativa|convenio\s*directo|concesi[oó]n\s*directa|'
    r'sin\s*inscripci|non\s*se\s*establece|no\s*requiere|no\s*precisa|'
    r'[\s\-\.,\n]*$)',
    re.IGNORECASE
)
_RE_EVENTO = re.compile(
    r'(?i)(firma|suscripci[oó]n|convenio|presupuest|aprobaci[oó]n|'
    r'entrada.*vigor|decreto.*concesi|resoluc.*concesi|fecha.*firma)',
    re.IGNORECASE
)

# ── Patrones sobre el texto normalizado ───────────────────────────────────────
_RE_DIA_SIGUIENTE = re.compile(
    r'dia\s*siguiente|siguiente.*dia|endema|seguinte|'
    r'dia\s*posterior|dia\s*despues|siguiente.*publicaci|'
    r'inmediato\s*dia|primer\s*dia\s*habil\s*(?:siguiente|posterior)|'
    r'dia\s*habil\s*siguiente|publicaci.*siguiente'
)
_RE_FECHA_AMD = re.compile(r'(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)')
_RE_FECHA_DMA = re.compile(r'(?<!\d)(\d{1,2})[/\-\.](\d{1,2})[/\-\.](\d{2,4})(?!\d)')
_RE_FECHA_SIN_SEP = re.compile(r'^(\d{2})(\d{2})(\d{4})$')
_RE_FECHA_TEXTO = re.compile(rf"(\d{{1,2}})\s+(?:de\s+|d')?({_MES})\s+(?:de\s+)?(\d{{4}})")
_RE_MES_ANO = re.compile(rf'^({_MES})\s+(?:de\s+)?(\d{{4}})$')

# ── Números en letra (castellano, catalán y gallego), ya normalizados ────────
_UNIDADES = {
    'es': {'un': 1, 'uno': 1, 'una': 1, 'dos': 2, 'tres': 3, 'cuatro': 4, 'cinco': 5,
           'seis': 6, 'siete': 7, 'ocho': 8, 'nueve': 9},
    'ca': {'u': 1, 'un': 1, 'una': 1, 'dos': 2, 'dues': 2, 'tres': 3, 'quatre': 4,
           'cinc': 5, 'sis': 6, 'set': 7, 'vuit': 8, 'nou': 9},
    'gl': {'un': 1, 'unha': 1, 'dous': 2, 'duas': 2, 'tres': 3, 'catro': 4, 'cinco': 5,
           'seis': 6, 'sete': 7, 'oito': 8, 'nove': 9},
}
_NUMEROS = {
    **_UNIDADES['es'], **_UNIDADES['ca'], **_UNIDADES['gl'],
    # castellano
    'diez': 10, 'once': 11, 'doce': 12, 'trece': 13, 'catorce': 14, 'quince': 15,
    'dieciseis': 16, 'diecisiete': 17, 'dieciocho': 18, 'diecinueve': 19,
    'veinte': 20, 'viente': 20, 'treinta': 30, 'cuarenta': 40, 'cincuenta': 50,
    'sesenta': 60, 'setenta': 70, 'ochenta': 80, 'noventa': 90,
    # catalán
    'deu': 10, 'onze': 11, 'dotze': 12, 'tretze': 13, 'catorze': 14, 'quinze': 15,
    'setze': 16, 'disset': 17, 'divuit': 18, 'dinou': 19, 'vint': 20, 'trenta': 30,
    'quaranta': 40, 'cinquanta': 50, 'seixanta': 60, 'setanta': 70, 'vuitanta': 80,
    'noranta': 90,
    # gallego
    'dez': 10, 'dezaseis': 16, 'dezasete': 17, 'dezaoito': 18, 'dezanove': 19,
    'vinte': 20, 'trinta': 30, 'corenta': 40, 'oitenta': 80,
    # compuestas del 21 al 29
    **{f'veinti{k}': 20 + v for k, v in _UNIDADES['es'].items()},
    **{f'vint-i-{k}': 20 + v for k, v in _UNIDADES['ca'].items()},
    **{f'vinte e {k}': 20 + v for k, v in _UNIDADES['gl'].items()},
}
_NUM = '|'.join(sorted(map(re.escape, _NUMEROS), key=len, reverse=True))

_ORD_UNIDADES = {'primer': 1, 'primero': 1, 'segundo': 2, 'tercer': 3, 'tercero': 3,
                 'cuarto': 4, 'quinto': 5, 'sexto': 6, 'septimo': 7, 'setimo': 7,
                 'octavo': 8, 'noveno': 9}
_ORD_DECENAS = {'decimo': 10, 'vigesimo': 20, 'trigesimo': 30}
_ORDINALES = {
    **_ORD_DECENAS, 'undecimo': 11, 'duodecimo': 12,
    **{f'{d}{sep}{u}': dv + uv for d, dv in _ORD_DECENAS.items()
       for u, uv in _ORD_UNIDADES.items() for sep in ('', ' ')},
    'dese': 10, 'quinze': 15, 'vinte': 20, 'trente': 30,           # catalán: desè, quinzè…
}
_ORD = '|'.join(sorted(map(re.escape, _ORDINALES), key=len, reverse=True))

_TIPO = r'\s*(?P<tipo>habil\w*|natural\w*)?'
# «15 días», «quince (15) días», «diez días (10) naturales», «10 hábiles», «01 mesos».
_RE_DURACION = re.compile(
    rf'(?<![\w-])(?P<n>\d+|{_NUM})\s*(?:\(\s*(?P<p>\d+|{_NUM})\s*\)\s*)?'
    r'(?:(?P<u>dias?|dies|meses|mes|mesos|anos?|anys?)\b(?:\s*\(\s*\d+\s*\))?|(?=habil|natural))'
    + _TIPO
)
# «15º día», «décimo día hábil», «decimo quinto dia», «desè dia».
_RE_ORDINAL = re.compile(rf'(?<![\w-])(?P<n>\d+\s*(?:o|a|er)|{_ORD})\s+dia\b' + _TIPO)

# Referencia de una duración: lo primero que aparece después de ella.
_RE_REFERENCIA = re.compile(
    r'(?P<pub>publica|anuncio|extract|convocat|bolet|butllet|diari|'
    r'\bb\.?o\.?[a-z.]{0,5}\b|\b(?:dog[av]?|doe|docm|dogc)\b)'
    r'|(?P<ini>\binici|\bcomienzo)'
    r'|(?P<otro>notifica|finaliz|terminaci|celebraci|realizaci|matricul|resoluci|'
    r'firma|concesi|adjudica|inscripci|\balta\b|incorporaci|cumplimi)'
)
# En text_inicio, una duración solo es una espera si lo dice el texto.
_RE_ESPERA_ANTES = re.compile(r'(?:transcurrid|trascurrid|tras|pasad)\w*\s*(?:los\s*)?$')
_RE_ESPERA_DESPUES = re.compile(r'^\s*despues\b')

Duracion = namedtuple('Duracion', 'n meses habiles inicio fin')

# Tipo que devuelve _estimar() -> valor de fecha_inicio_origen / fecha_fin_origen.
_ORIGEN = {'explicita': 'texto', 'relativa': 'calculada'}


def format_fecha(fecha_):
    if fecha_ is not None:
        return datetime.fromisoformat(str(fecha_))
    return None


def _fecha(y, mo, d):
    try:
        return datetime(y, mo, d)
    except ValueError:
        return None


def _parse_fecha_texto(texto):
    """Fecha escrita en el texto, o None (también si la fecha no existe)."""
    t = _norm(texto)
    if not t:
        return None

    m = _RE_FECHA_SIN_SEP.match(t.replace(' ', ''))
    if m:
        f = _fecha(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if f:
            return f

    m = _RE_FECHA_AMD.search(t)
    if m:
        return _fecha(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    m = _RE_FECHA_DMA.search(t)
    if m:
        y = int(m.group(3))
        f = _fecha(y + 2000 if y < 100 else y, int(m.group(2)), int(m.group(1)))
        if f:
            return f

    m = _RE_FECHA_TEXTO.search(t)
    if m:
        f = _fecha(int(m.group(3)), _MESES[m.group(2)], int(m.group(1)))
        if f:
            return f

    m = _RE_MES_ANO.match(t)
    if m:
        return _fecha(int(m.group(2)), _MESES[m.group(1)], 1)

    return None


def _add_months(dt, months):
    month = dt.month - 1 + months
    year = dt.year + month // 12
    month = month % 12 + 1
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    days_in = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    return dt.replace(year=year, month=month, day=min(dt.day, days_in[month - 1]))


def _numero(valor):
    return int(valor) if valor.isdigit() else _NUMEROS[valor]


def _duracion(norm: str):
    """Primera duración u ordinal del texto normalizado, o None."""
    candidatas = []
    m = _RE_DURACION.search(norm)
    if m:
        n, p = m.group('n'), m.group('p')
        n = _numero(p if p and p.isdigit() else n)   # con letra y cifra, manda la cifra
        unidad = m.group('u') or 'dias'
        meses = unidad.startswith('mes')
        if unidad.startswith('an'):
            n, meses = n * 12, True
        candidatas.append(Duracion(n, meses, bool((m.group('tipo') or '').startswith('habil')),
                                   m.start(), m.end()))
    m = _RE_ORDINAL.search(norm)
    if m:
        raw = m.group('n')
        n = int(re.match(r'\d+', raw).group()) if raw[0].isdigit() else _ORDINALES[raw]
        candidatas.append(Duracion(n, False, bool((m.group('tipo') or '').startswith('habil')),
                                   m.start(), m.end()))
    return min(candidatas, key=lambda d: d.inicio) if candidatas else None


def _referencia(resto: str):
    """'pub', 'ini', 'otro' o None: la primera referencia tras la duración."""
    m = _RE_REFERENCIA.search(resto)
    return m.lastgroup if m else None


def _sumar(base, d: Duracion):
    """base + duración. N días hábiles cuentan como N × 1,4 naturales, hacia abajo."""
    if d.meses:
        return _add_months(base, d.n)
    return base + timedelta(days=d.n * 14 // 10 if d.habiles else d.n)


def _estimar(texto, fecha_recepcion, *, inicio=None, es_fin=True):
    """(fecha, tipo) de un texto útil: tipo 'explicita', 'relativa' o None."""
    fecha = _parse_fecha_texto(texto)
    if fecha:
        return fecha, 'explicita'
    if _RE_EVENTO.search(texto):
        return None, None

    norm = _norm(texto)
    d = _duracion(norm)
    if d and es_fin:
        ref = _referencia(norm[d.fin:])
        if ref == 'pub':
            base = fecha_recepcion
        elif ref == 'ini':
            base = inicio
        elif ref is None:
            base = inicio or fecha_recepcion
        else:                               # otro hecho: no se estima
            base = None
        return (_sumar(base, d), 'relativa') if base else (None, None)
    if d and fecha_recepcion and (_RE_ESPERA_ANTES.search(norm[:d.inicio])
                                  or _RE_ESPERA_DESPUES.match(norm[d.fin:])):
        return _sumar(fecha_recepcion, d), 'relativa'

    if fecha_recepcion and _RE_DIA_SIGUIENTE.search(norm):
        return fecha_recepcion + timedelta(days=1), 'relativa'
    return None, None


def resolver_fechas(json_, fecha_recepcion, ahora=None):
    """Resuelve fechaInicio/fechaFin y el estado de vigencia de una convocatoria.

    `ahora` es inyectable (por defecto `datetime.now()` en el momento de la
    llamada, no en el de importar el módulo) para poder fijar la fecha "hoy"
    en los tests sin depender del reloj de la máquina.
    """
    if ahora is None:
        ahora = datetime.now()

    text_inicio = json_.get('textInicio')
    text_fin = json_.get('textFin')
    flag_abierto = json_.get('abierto', False)
    descripcion = (json_.get('descripcion') or '').strip()

    def _texto_util(t):
        return t and t != descripcion and not _RE_NULA.match(t)

    # La fecha de BDNS manda: el texto solo se usa para el campo que BDNS deja
    # vacío. El origen se guarda (migración 014) para que el usuario final
    # distinga una fecha de BDNS de una escrita en el texto o calculada.
    fechaInicio = format_fecha(json_.get('fechaInicioSolicitud'))
    inicio_origen = 'bdns' if fechaInicio is not None else None
    if fechaInicio is None and text_inicio and _texto_util(text_inicio.strip()):
        fechaInicio, tipo = _estimar(text_inicio.strip(), fecha_recepcion, es_fin=False)
        inicio_origen = _ORIGEN.get(tipo)

    fechaFin = format_fecha(json_.get('fechaFinSolicitud'))
    fin_origen = 'bdns' if fechaFin is not None else None
    if fechaFin is None and text_fin and _texto_util(text_fin.strip()):
        fechaFin, tipo = _estimar(text_fin.strip(), fecha_recepcion, inicio=fechaInicio)
        fin_origen = _ORIGEN.get(tipo)

    # Se compara por día, no por instante: las fechas valen 00:00 y el día de
    # fin de plazo la convocatoria sigue abierta (ahora <= fechaFin con
    # datetimes la daba por cerrada desde las 00:00 de ese mismo día).
    hoy = ahora.date()
    if flag_abierto and fechaInicio is None and fechaFin is None:
        estado = 'Indefinida'
    elif fechaFin is not None:
        if fechaInicio is not None and hoy < fechaInicio.date():
            estado = 'Pendiente'
        elif hoy <= fechaFin.date():
            estado = 'Abierta'
        else:
            estado = 'Cerrada'
    elif flag_abierto:
        estado = 'Indefinida'
    else:
        estado = 'SinDatos'

    return {
        'fechaInicio':        fechaInicio,
        'fechaFin':           fechaFin,
        'inicioOrigen':       inicio_origen,
        'finOrigen':          fin_origen,
        'estadoVigencia':     estado,
        'textInicioOriginal': text_inicio,
        'textFinOriginal':    text_fin,
    }
