import hashlib
import json
import time
from html.parser import HTMLParser

import requests
from keywords.db import Database, conectar
from variables import variables_
from keywords import get_organo
from keywords import scorer as _scorer
from keywords import embedder as _embedder
from keywords.resolucion_fechas import format_fecha, resolver_fechas
URLAPI = 'https://www.infosubvenciones.es/bdnstrans/api/'

_df_organos = None


def _get_df_organos():
    """Carga (y cachea) el catálogo de órganos BDNS. Perezoso: la 1ª llamada
    real hace las peticiones HTTP; las siguientes reutilizan el resultado."""
    global _df_organos
    if _df_organos is None:
        _df_organos = get_organo.main()
    return _df_organos


def json_documentos(documentos, codigoBDNS):
    lista_json = []
    if len(documentos) > 0:
        for documento in documentos:
            id = documento["id"]
            json_doc = {}
            json_doc['id_document'] = documento["id"]
            json_doc['name_document'] = documento["nombreFic"]
            url = f'https://www.infosubvenciones.es/bdnstrans/GE/es/convocatoria/{codigoBDNS}/document/{id}'
            json_doc['enlaceDocumento'] = url
            lista_json.append(json_doc)
    return lista_json


def presupuesto(presupuestoTotal):
    if presupuestoTotal is None:
        return None
    miles_translator = str.maketrans(".,", ",.")
    numero = f"{presupuestoTotal:,}".translate(miles_translator)
    numero += " €"
    return numero


# ── PostgreSQL: helpers de catálogo ───────────────────────────────────────────

def _to_pg_int_array(lst):
    """Convierte una lista Python a literal de array PostgreSQL: '{1,2,3}'."""
    if not lst:
        return '{}'
    return '{' + ','.join(str(x) for x in lst) + '}'


# ── Caché por ejecución: órganos, catálogos y configuración de scoring ───────
#
# Cada tarea es un proceso, así que el módulo vive lo que la ejecución (igual
# que _df_organos). Se carga al primer uso con 3 sentencias y después solo se
# va a la base de datos para crear un órgano o un elemento de catálogo que no
# estaba. La configuración de scoring queda fija para toda la ejecución: todas
# las convocatorias se puntúan con el mismo pesos_snapshot.
# Tests: llamar a reiniciar_cache() en setUp (cada test trae su base de datos).

class _Cache:
    def __init__(self, db: Database):
        # (nivel1, nivel2 or '', nivel3 or '') -> [id, id_bdns_nivel3].
        # organos no tiene restricción única: con duplicados gana el de menor
        # id, como el primer resultado de la consulta por convocatoria de antes.
        self.organos = {}
        for f in db.query(
                "SELECT id, nivel1, COALESCE(nivel2,''), COALESCE(nivel3,''), id_bdns_nivel3 "
                "FROM organos ORDER BY id") or []:
            self.organos.setdefault((f[1], f[2], f[3]), [f[0], f[4]])
        # (tipo, codigo) -> id
        self.catalogos = {(f[0], f[1]): f[2] for f in
                          db.query("SELECT tipo, codigo, id FROM catalogo_items") or []}
        self.pesos, self.umbrales = _scorer.cargar_config_activa(db)
        # Órganos cuyo id_bdns_nivel3 NULL ya se intentó resolver en esta ejecución.
        self.reintentados = set()


_cache = None


def _get_cache(db: Database) -> _Cache:
    global _cache
    if _cache is None:
        _cache = _Cache(db)
    return _cache


def reiniciar_cache() -> None:
    """Olvida la caché: la siguiente consulta la vuelve a cargar."""
    global _cache
    _cache = None


def buscar_organo_id(db: Database, nivel1, nivel2, nivel3):
    """Devuelve el id SERIAL del órgano; lo inserta si no existe.

    Lee de la caché por ejecución. Un órgano que no está en ella se busca en
    la base de datos antes de insertarlo: organos no tiene restricción única,
    y otra tarea pudo crearlo después de cargar la caché.

    De paso resuelve y persiste id_bdns_nivel3 -el ID numérico que BDNS usa
    para este órgano en su propio catálogo, necesario para /convocatorias/
    busqueda?organos=X en V9- la primera vez que se ve este órgano. Si quedó
    NULL en un intento anterior, lo reintenta UNA vez por ejecución.
    Así resolverHistorial.py solo hace un JOIN, sin volver a tocar texto de
    organismos ni llamar a /organos.
    """
    cache = _get_cache(db)
    clave = (nivel1 or '', nivel2 or '', nivel3 or '')
    entrada = cache.organos.get(clave)
    if entrada is None:
        result = db.query(
            "SELECT id, id_bdns_nivel3 FROM organos "
            "WHERE nivel1 = %s AND COALESCE(nivel2,'') = %s AND COALESCE(nivel3,'') = %s "
            "ORDER BY id LIMIT 1",
            data=clave
        )
        if result:
            entrada = cache.organos[clave] = [result[0][0], result[0][1]]
        else:
            entrada = cache.organos[clave] = _insertar_organo(db, nivel1, nivel2, nivel3)
            cache.reintentados.add(clave)       # recién intentado al insertar

    organo_id, id_bdns_nivel3 = entrada
    if id_bdns_nivel3 is None and clave not in cache.reintentados:
        cache.reintentados.add(clave)
        id_bdns_nivel3 = get_id_organo_bdns(nivel3)
        if id_bdns_nivel3 is not None:
            db.query(
                "UPDATE organos SET id_bdns_nivel3 = %s WHERE id = %s",
                data=(id_bdns_nivel3, organo_id)
            )
            entrada[1] = id_bdns_nivel3
    return organo_id


def _insertar_organo(db: Database, nivel1, nivel2, nivel3) -> list:
    tipo = 4
    for n in [nivel3, nivel2, nivel1]:
        if n:
            df_organos = _get_df_organos()
            fila = df_organos[df_organos['organo'] == n]
            if len(fila) > 0:
                tipo = variables_.dict_tipe.get(fila['tipe'].values[0], 4)
                break

    id_bdns_nivel3 = get_id_organo_bdns(nivel3)
    result = db.query(
        "INSERT INTO organos (nivel1, nivel2, nivel3, tipo, id_bdns_nivel3) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        data=(nivel1 or '', nivel2, nivel3, tipo, id_bdns_nivel3)
    )
    return [result[0][0], id_bdns_nivel3]


def buscar_o_insertar_catalogo(db: Database, tipo, codigo, nombre):
    """Devuelve el id SERIAL de un elemento de catálogo; lo inserta si no
    existe. Lee de la caché por ejecución; catalogo_items tiene UNIQUE (tipo,
    codigo), así que si otro proceso lo creó a la vez el INSERT no devuelve
    fila y se lee con un SELECT."""
    cache = _get_cache(db)
    clave = (tipo, str(codigo))
    if clave in cache.catalogos:
        return cache.catalogos[clave]
    result = db.query(
        "INSERT INTO catalogo_items (tipo, codigo, nombre) VALUES (%s, %s, %s) "
        "ON CONFLICT (tipo, codigo) DO NOTHING RETURNING id",
        data=(tipo, clave[1], nombre)
    )
    if not result:
        result = db.query(
            "SELECT id FROM catalogo_items WHERE tipo = %s AND codigo = %s",
            data=clave
        )
    if not result:
        return None
    cache.catalogos[clave] = result[0][0]
    return result[0][0]


def _get_sectores_ids(db: Database, sectores):
    ids = []
    for s in sectores:
        id_ = buscar_o_insertar_catalogo(db, 'sector', s['codigo'], s['descripcion'])
        if id_:
            ids.append(id_)
    return ids


def _get_regiones_ids(db: Database, regiones):
    """
    La API devuelve regiones como {"descripcion": "ES70 - CANARIAS"}.
    Parseamos el código NUTS (ES70) y el nombre, y los insertamos en
    catalogo_items con tipo='region' igual que el resto de catálogos.
    """
    ids = []
    for r in regiones:
        desc = r.get('descripcion', '')
        if not desc:
            continue
        partes = desc.split(' - ', 1)
        codigo = partes[0].strip()          # ej. "ES70"
        nombre = partes[1].strip() if len(partes) > 1 else codigo
        id_ = buscar_o_insertar_catalogo(db, 'region', codigo, nombre)
        if id_:
            ids.append(id_)
    return ids


def _get_beneficiarios_ids(db: Database, beneficiarios):
    ids = []
    for b in beneficiarios:
        desc = b['descripcion'].strip().upper()
        codigo = variables_.beneficiarios.get(desc, 0)
        id_ = buscar_o_insertar_catalogo(db, 'beneficiario', str(codigo), desc)
        if id_:
            ids.append(id_)
    return ids


def _get_instrumentos_ids(db: Database, instrumentos):
    ids = []
    for i in instrumentos:
        desc = i['descripcion'].strip().upper()
        codigo = variables_.instrumentos.get(desc, 0)
        id_ = buscar_o_insertar_catalogo(db, 'instrumento', str(codigo), desc)
        if id_:
            ids.append(id_)
    return ids


def _get_objetivos_ids(db: Database, objetivos):
    ids = []
    for o in objetivos:
        desc = o['descripcion']
        id_ = buscar_o_insertar_catalogo(db, 'objetivo', desc, desc)
        if id_:
            ids.append(id_)
    return ids
 

def get_id_organo_bdns(nivel3_desc: str):
    """
    Devuelve el ID numérico BDNS del órgano nivel3 consultando df_organos.
    El df_organos almacena IDs como string (ej. '12345'); se convierte a int.
    Devuelve None si no se encuentra o no es convertible a entero.

    Se llama SOLO desde buscar_organo_id(), que persiste el resultado en
    organos.id_bdns_nivel3. No la llames por convocatoria: para eso está la
    columna ya resuelta (resolverHistorial.py la lee con un JOIN).
    """
    if not nivel3_desc:
        return None
    df_organos = _get_df_organos()
    fila = df_organos[df_organos['organo'] == nivel3_desc]
    if len(fila) == 0:
        return None
    try:
        return int(fila['ID'].values[0])
    except (ValueError, TypeError):
        return None


# ── Guardado por lotes: preparación y sentencias ─────────────────────────────

_SQL_UPSERT = '''
    INSERT INTO convocatorias (
        id, codigo_bdns, numero_convocatoria, organo_id,
        descripcion, descripcion_leng, tipo_convocatoria, sede_electronica,
        presupuesto_total, fecha_recepcion,
        fecha_inicio_solicitud, fecha_fin_solicitud,
        fecha_inicio_origen, fecha_fin_origen,
        text_inicio, text_fin, abierto_indefinido, estado_vigencia,
        bases_reguladoras, url_bases_reguladoras,
        publica_diario_oficial, ayuda_estado,
        finalidad_id, reglamento_id,
        sectores_ids, regiones_ids, beneficiarios_ids,
        instrumentos_ids, objetivos_ids,
        procesada, fuente
    ) VALUES %s
    ON CONFLICT (id) DO UPDATE SET
        codigo_bdns            = EXCLUDED.codigo_bdns,
        numero_convocatoria    = EXCLUDED.numero_convocatoria,
        organo_id              = EXCLUDED.organo_id,
        descripcion            = EXCLUDED.descripcion,
        descripcion_leng       = EXCLUDED.descripcion_leng,
        tipo_convocatoria      = EXCLUDED.tipo_convocatoria,
        sede_electronica       = EXCLUDED.sede_electronica,
        presupuesto_total      = EXCLUDED.presupuesto_total,
        fecha_recepcion        = EXCLUDED.fecha_recepcion,
        fecha_inicio_solicitud = EXCLUDED.fecha_inicio_solicitud,
        fecha_fin_solicitud    = EXCLUDED.fecha_fin_solicitud,
        fecha_inicio_origen    = EXCLUDED.fecha_inicio_origen,
        fecha_fin_origen       = EXCLUDED.fecha_fin_origen,
        text_inicio            = EXCLUDED.text_inicio,
        text_fin               = EXCLUDED.text_fin,
        abierto_indefinido     = EXCLUDED.abierto_indefinido,
        estado_vigencia        = EXCLUDED.estado_vigencia,
        bases_reguladoras      = EXCLUDED.bases_reguladoras,
        url_bases_reguladoras  = EXCLUDED.url_bases_reguladoras,
        publica_diario_oficial = EXCLUDED.publica_diario_oficial,
        ayuda_estado           = EXCLUDED.ayuda_estado,
        finalidad_id           = EXCLUDED.finalidad_id,
        reglamento_id          = EXCLUDED.reglamento_id,
        sectores_ids           = EXCLUDED.sectores_ids,
        regiones_ids           = EXCLUDED.regiones_ids,
        beneficiarios_ids      = EXCLUDED.beneficiarios_ids,
        instrumentos_ids       = EXCLUDED.instrumentos_ids,
        objetivos_ids          = EXCLUDED.objetivos_ids,
        -- Huella de BDNS: se vacía y solo la escribe _anotar() si la convocatoria
        -- termina completa (no escribirla aquí: ver migración 017, D2).
        bdns_hash              = NULL,
        updated_at             = NOW()
'''
_PLANTILLA_UPSERT = (
    '(' + ', '.join(['%s'] * 24)
    + ', CAST(%s AS integer[]), CAST(%s AS integer[]), CAST(%s AS integer[]),'
      " CAST(%s AS integer[]), CAST(%s AS integer[]), FALSE, 'bdns')"
)

# Documentos: se borran SOLO los que BDNS ya no lista (sus chunks caen en
# cascada: correcto); con la lista vacía se borran todos. Los que ya existen
# se dejan intactos: conservan su id y sus chunks (ON CONFLICT depende del
# índice único idx_docs_conv_url, migración 006).
_SQL_BORRAR_DOCUMENTOS = '''
    DELETE FROM documentos d
    USING (VALUES %s) AS v (convocatoria_id, urls)
    WHERE d.convocatoria_id = v.convocatoria_id AND d.url <> ALL(v.urls)
'''
_SQL_INSERTAR_DOCUMENTOS = '''
    INSERT INTO documentos (convocatoria_id, nombre, url) VALUES %s
    ON CONFLICT (convocatoria_id, url) DO NOTHING
'''


# Anuncios (migración 017): mismo patrón que los documentos. Se borran los que
# BDNS ya no lista (con la lista vacía, todos) y los demás se insertan o se
# actualizan; updated_at solo se mueve si cambia algún dato.
_SQL_BORRAR_ANUNCIOS = '''
    DELETE FROM anuncios a
    USING (VALUES %s) AS v (convocatoria_id, nums)
    WHERE a.convocatoria_id = v.convocatoria_id AND a.num_anuncio <> ALL(v.nums)
'''
_COLUMNAS_ANUNCIO = ('titulo', 'titulo_leng', 'texto_html', 'texto', 'texto_leng', 'url', 'cve',
                     'diario_oficial', 'fecha_publicacion')
_SQL_INSERTAR_ANUNCIOS = (
    'INSERT INTO anuncios (convocatoria_id, num_anuncio, ' + ', '.join(_COLUMNAS_ANUNCIO) + ')'
    ' VALUES %s ON CONFLICT (convocatoria_id, num_anuncio) DO UPDATE SET '
    + ', '.join(f'{c} = EXCLUDED.{c}' for c in _COLUMNAS_ANUNCIO) + ', updated_at = NOW()'
    ' WHERE (' + ', '.join(f'anuncios.{c}' for c in _COLUMNAS_ANUNCIO) + ')'
    ' IS DISTINCT FROM (' + ', '.join(f'EXCLUDED.{c}' for c in _COLUMNAS_ANUNCIO) + ')'
)
_PLANTILLA_ANUNCIO = '(%s::bigint, %s::bigint, ' + ', '.join(['%s'] * 8) + ', %s::date)'

# Huellas guardadas del lote (atajo «sin cambios») y anotación final.
_SQL_HUELLAS = "SELECT id, bdns_hash FROM convocatorias WHERE id = ANY(%s)"
_SQL_ANOTAR = '''
    UPDATE convocatorias c
    SET revisada_at = NOW(), bdns_hash = COALESCE(v.hash, c.bdns_hash)
    FROM (VALUES %s) AS v (codigo, hash)
    WHERE c.codigo_bdns = v.codigo
'''


def huella_bdns(dat: dict) -> str:
    """sha256 del detalle de BDNS sin 'advertencia' (texto legal que no es un
    dato de la convocatoria), con las claves ordenadas: igual si BDNS no ha
    cambiado nada, distinta si cambia cualquier campo, anuncio o documento."""
    sin_aviso = {k: v for k, v in dat.items() if k != 'advertencia'}
    texto = json.dumps(sin_aviso, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                       default=str)
    return hashlib.sha256(texto.encode('utf-8')).hexdigest()


class _TextoPlano(HTMLParser):
    """HTML de BDNS a texto: un salto de línea por bloque, espacios juntados y
    entidades decodificadas (convert_charrefs). Solo biblioteca estándar."""
    _BLOQUES = {'p', 'br', 'li', 'div', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
                'ul', 'ol', 'table', 'blockquote'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.partes = []

    def handle_starttag(self, tag, attrs):
        if tag in self._BLOQUES:
            self.partes.append('\n')

    def handle_endtag(self, tag):
        if tag in self._BLOQUES:
            self.partes.append('\n')

    def handle_data(self, data):
        self.partes.append(data)


def html_a_texto(html):
    """Texto plano de un HTML de BDNS; None si viene vacío o sin texto."""
    if not html or not str(html).strip():
        return None
    lector = _TextoPlano()
    lector.feed(str(html))
    lector.close()
    lineas = (' '.join(linea.split()) for linea in ''.join(lector.partes).split('\n'))
    return '\n'.join(l for l in lineas if l) or None


def _vacio(valor):
    """None para los campos que BDNS da vacíos."""
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    return valor


def filas_anuncios(conv_id, anuncios) -> list:
    """Filas del INSERT de anuncios de una convocatoria, una por numAnuncio
    (sin numAnuncio no hay clave: se omite; repetido, gana el último)."""
    filas = {}
    for a in anuncios or ():
        num = a.get('numAnuncio')
        if num is None:
            continue
        fecha = _vacio(a.get('datPublicacion'))
        filas[int(num)] = (
            conv_id, int(num), _vacio(a.get('titulo')), _vacio(a.get('tituloLeng')),
            _vacio(a.get('texto')), html_a_texto(a.get('texto')), html_a_texto(a.get('textoLeng')),
            _vacio(a.get('url')), _vacio(a.get('cve')), _vacio(a.get('desDiarioOficial')),
            str(fecha)[:10] if fecha else None)
    return list(filas.values())


class _Conv:
    """Una convocatoria canónica descargada, a lo largo de las fases."""
    __slots__ = ('codigo', 'dat', 'fila', 'hash')

    def __init__(self, codigo: str, dat: dict):
        self.codigo = codigo          # el código pedido a BDNS
        self.dat = dat
        self.fila = None              # valores del UPSERT (fase 2)
        self.hash = huella_bdns(dat)  # huella del detalle descargado

    @property
    def id(self):
        return self.dat.get('id')


def _fila_upsert(dat, db: Database) -> tuple:
    """Valores del UPSERT de una convocatoria: fechas, órgano y catálogos
    (de la caché por ejecución). Cualquier excepción se propaga."""
    fecha_recepcion = format_fecha(str(dat['fechaRecepcion']))
    fechas = resolver_fechas(dat, fecha_recepcion)

    organo = dat['organo']
    organo_id = buscar_organo_id(
        db, organo.get('nivel1'), organo.get('nivel2'), organo.get('nivel3')
    )

    finalidad_id = None
    if dat.get('descripcionFinalidad'):
        desc_f = dat['descripcionFinalidad'].strip().upper()
        id_f_num = variables_.inverted_finalidades.get(desc_f, 0)
        finalidad_id = buscar_o_insertar_catalogo(db, 'finalidad', str(id_f_num), desc_f)

    reglamento_id = None
    if dat.get('reglamento'):
        desc_r = dat['reglamento']['descripcion'].upper()
        id_r_num = variables_.inverted_reglamentos.get(desc_r, 0)
        reglamento_id = buscar_o_insertar_catalogo(db, 'reglamento', str(id_r_num), desc_r)

    return (
        dat['id'],
        str(dat['codigoBDNS']),
        dat.get('numeroConvocatoria'),
        organo_id,
        dat['descripcion'],
        dat.get('descripcionLeng'),
        dat.get('tipoConvocatoria'),
        dat.get('sedeElectronica'),
        dat.get('presupuestoTotal'),
        fecha_recepcion,
        fechas['fechaInicio'],
        fechas['fechaFin'],
        fechas['inicioOrigen'],
        fechas['finOrigen'],
        fechas['textInicioOriginal'],
        fechas['textFinOriginal'],
        bool(dat.get('abierto', False)),
        fechas['estadoVigencia'],
        dat.get('descripcionBasesReguladoras'),
        dat.get('urlBasesReguladoras'),
        bool(dat.get('sePublicaDiarioOficial', False)),
        dat.get('ayudaEstado'),
        finalidad_id,
        reglamento_id,
        _to_pg_int_array(_get_sectores_ids(db, dat.get('sectores', []))),
        _to_pg_int_array(_get_regiones_ids(db, dat.get('regiones', []))),
        _to_pg_int_array(_get_beneficiarios_ids(db, dat.get('tiposBeneficiarios', []))),
        _to_pg_int_array(_get_instrumentos_ids(db, dat.get('instrumentos', []))),
        _to_pg_int_array(_get_objetivos_ids(db, dat.get('objetivos', []))),
    )


def _upsert(db: Database, convs) -> None:
    db.ejecutar_lote(_SQL_UPSERT, [c.fila for c in convs], template=_PLANTILLA_UPSERT)


def _guardar_documentos(db: Database, convs) -> None:
    """Dos sentencias para todo el lote, como antes por convocatoria: un
    corte entre ellas se corrige al volver a guardar."""
    borrar, insertar = [], []
    for c in convs:
        docs = json_documentos(c.dat.get('documentos') or [], c.dat['codigoBDNS'])
        borrar.append((c.id, [d['enlaceDocumento'] for d in docs]))
        insertar += [(c.id, d['name_document'], d['enlaceDocumento']) for d in docs]
    db.ejecutar_lote(_SQL_BORRAR_DOCUMENTOS, borrar, template='(%s::bigint, %s::text[])')
    db.ejecutar_lote(_SQL_INSERTAR_DOCUMENTOS, insertar)


def _guardar_anuncios(db: Database, convs) -> None:
    """Dos sentencias para todo el lote, como los documentos."""
    borrar, insertar = [], []
    for c in convs:
        filas = filas_anuncios(c.id, c.dat.get('anuncios'))
        borrar.append((c.id, [f[1] for f in filas]))
        insertar += filas
    db.ejecutar_lote(_SQL_BORRAR_ANUNCIOS, borrar, template='(%s::bigint, %s::bigint[])')
    db.ejecutar_lote(_SQL_INSERTAR_ANUNCIOS, insertar, template=_PLANTILLA_ANUNCIO)


def _sin_cambios(db: Database, convs) -> set:
    """ids de las convocatorias cuya huella guardada coincide con la del
    detalle descargado. Si la consulta falla, ninguna: se procesan enteras."""
    if not convs:
        return set()
    try:
        guardadas = {f[0]: f[1] for f in db.query(_SQL_HUELLAS, data=([c.id for c in convs],)) or []}
    except Exception as e:
        print(f'[lote] no se pudieron leer las huellas ({e!r}): se procesa todo', flush=True)
        return set()
    return {c.id for c in convs if guardadas.get(c.id) is not None and guardadas[c.id] == c.hash}


def _anotar(db: Database, pedidos, huellas, ejecucion) -> None:
    """revisada_at de todo lo pedido a BDNS y la huella de lo que quedó
    completo (huellas: {codigo: hash}). Una sentencia por lote. Si falla se
    registra como 'cierre' y no cambia nada más: sin huella, la próxima vez se
    procesan enteras."""
    try:
        db.ejecutar_lote(_SQL_ANOTAR, [(c, huellas.get(c)) for c in pedidos],
                         template='(%s::text, %s::text)')
    except Exception as e:
        ejecucion.registrar('cierre', e, contexto={'fase': 'anotar', 'convocatorias': len(pedidos)})


def _puntuar(db: Database, convs) -> None:
    cache = _get_cache(db)
    _scorer.guardar_lote(db, [_scorer.calcular_resultado(c.dat, cache.pesos, cache.umbrales)
                              for c in convs])


def _embeber(db: Database, convs) -> None:
    pares = _embedder.textos_para_lote([c.dat for c in convs])
    if not pares:
        return
    ids = [conv_id for conv_id, _ in pares]
    _embedder.guardar_lote(db, zip(ids, _embedder.calcular_lote(t for _, t in pares)))


def _fase(etapa, items, fn, ejecucion, *, nombre=None, conv_id=None) -> list:
    """Aplica fn(items) a todo el lote. Si lanza, la repite item a item para
    aislar al culpable: los que vuelven a fallar se registran con su etapa,
    su codigo_bdns y su convocatoria_id (conv_id(item); por defecto su id) y
    se excluyen. Devuelve los items que pasaron, en orden. Un lote de 1 que
    falla se registra sin reintento."""
    items = list(items)
    if not items:
        return []
    conv_id = conv_id or (lambda item: item.id)
    try:
        fn(items)
        return items
    except Exception as e:
        if len(items) == 1:
            ejecucion.registrar(etapa, e, codigo_bdns=items[0].codigo,
                                convocatoria_id=conv_id(items[0]))
            return []
    print(f'[lote] fase {nombre or etapa}: fallback a {len(items)} convocatorias', flush=True)
    pasan = []
    for item in items:
        try:
            fn([item])
            pasan.append(item)
        except Exception as e:
            ejecucion.registrar(etapa, e, codigo_bdns=item.codigo,
                                convocatoria_id=conv_id(item))
    return pasan


def conect_database() -> Database:
    return conectar()


def select_convocatorias_vigencia_temporal(db: Database):
    """Convocatorias cuyo estado puede cambiar solo con el paso del tiempo
    (Pendiente -> Abierta -> Cerrada), con lo necesario para recalcularlo
    con resolucion_fechas.resolver_fechas()."""
    return db.query(
        "SELECT id, descripcion, fecha_recepcion, fecha_inicio_solicitud, "
        "       fecha_fin_solicitud, text_inicio, text_fin, abierto_indefinido, "
        "       estado_vigencia "
        "FROM convocatorias "
        "WHERE estado_vigencia IN ('Abierta', 'Pendiente')"
    )


# Revisión en BDNS (updateInfo.py): grupo de cadencia de cada convocatoria.
# 1 diario: Abierta/Pendiente. 2 semanal: Indefinida, SinDatos, y Cerradas
# de los últimos 90 días cuyo fin calculó el robot (calculada/texto: BDNS puede
# publicar después la fecha real y reabrirla). 3 mensual: el resto de Cerradas.
_SQL_GRUPO = '''
    CASE WHEN estado_vigencia IN ('Abierta', 'Pendiente') THEN 1
         WHEN estado_vigencia IN ('Indefinida', 'SinDatos')
           OR (estado_vigencia = 'Cerrada'
               AND fecha_fin_origen IN ('calculada', 'texto')
               AND fecha_fin_solicitud >= CURRENT_DATE - 90) THEN 2
         ELSE 3 END'''
# Las que tocan hoy. Por días, no por horas: una ejecución que un día acabe
# más tarde no deja fuera las del día siguiente. Solo códigos de BDNS (numéricos):
# las filas manuales y de pruebas (M000001...) no existen en BDNS, que
# respondería 204 y las cerraría.
_SQL_TOCA_REVISAR = f'''
    SELECT id, codigo_bdns, estado_vigencia, revisada_at, grupo FROM (
        SELECT id, codigo_bdns, estado_vigencia, revisada_at, {_SQL_GRUPO} AS grupo
        FROM convocatorias WHERE codigo_bdns ~ '^[0-9]+$') g
    WHERE revisada_at IS NULL
       OR (grupo = 1 AND revisada_at::date <  CURRENT_DATE)
       OR (grupo = 2 AND revisada_at::date <= CURRENT_DATE - 7)
       OR (grupo = 3 AND revisada_at::date <= CURRENT_DATE - 30)'''


def select_convocatorias_a_revisar(db: Database, limite: int):
    """Las que tocan revisar hoy por su cadencia: por grupo y, dentro de cada
    uno, la revisión más antigua primero (las nunca revisadas antes)."""
    return db.query(
        f"SELECT * FROM ({_SQL_TOCA_REVISAR}) t "
        "ORDER BY grupo, revisada_at NULLS FIRST, id DESC LIMIT %s",
        data=(limite,)) or []


def contar_convocatorias_a_revisar(db: Database) -> dict:
    """{grupo: n} de las que tocan revisar hoy, sin tope."""
    return {f[0]: f[1] for f in db.query(
        f"SELECT grupo, count(*) FROM ({_SQL_TOCA_REVISAR}) t GROUP BY grupo") or []}


def select_convocatoria_por_codigo(db: Database, codigo):
    """La convocatoria guardada con ese codigo_bdns, con su grupo, toque o no
    por cadencia (updateInfo.py --codigo)."""
    return db.query(
        f"SELECT id, codigo_bdns, estado_vigencia, revisada_at, {_SQL_GRUPO} AS grupo "
        "FROM convocatorias WHERE codigo_bdns = %s", data=(str(codigo),)) or []


def prueba(db: Database):
    return db.query("SELECT codigo_bdns FROM convocatorias WHERE codigo_bdns = '867073'")


def update_date(db: Database, id_convo, estado: str = 'Cerrada'):
    db.query(
        "UPDATE convocatorias SET estado_vigencia = %s WHERE id = %s",
        data=(estado, id_convo)
    )


TIPOS_CANONICOS = ('Concurrencia competitiva - canónica', 'Concesión directa - canónica')
_INTENTOS_DESCARGA = 5
TAM_LOTE = 50


class _Ritmo:
    """Pausa entre dos peticiones de detalle a BDNS, nunca antes de la
    primera. Se comparte entre los lotes de una misma llamada a
    procesar_convocatorias, así que también hay pausa entre lotes."""

    def __init__(self, pausa, dormir):
        self.pausa, self.dormir, self.primera = pausa, dormir, True

    def antes_de_pedir(self) -> None:
        if not self.primera and self.pausa:
            self.dormir(self.pausa)
        self.primera = False


def procesar_convocatorias(codigos, db: Database, tipe, ejecucion, *, pausa=0,
                           dormir=time.sleep, tam_lote=TAM_LOTE) -> dict:
    """Procesa una lista de convocatorias en lotes de tam_lote y devuelve
    {codigo: resultado} (ver procesar_lote). Quita los códigos repetidos
    conservando el orden: el listado de BDNS puede repetirlos entre páginas,
    y un mismo id dos veces en un INSERT … ON CONFLICT DO UPDATE lo rechaza
    PostgreSQL. `pausa` (segundos) separa cada dos peticiones a BDNS."""
    unicos = list(dict.fromkeys(str(c) for c in codigos))
    ritmo = _Ritmo(pausa, dormir)
    resultados = {}
    for i in range(0, len(unicos), tam_lote):
        resultados.update(procesar_lote(unicos[i:i + tam_lote], db, tipe, ejecucion,
                                        ritmo=ritmo))
    return resultados


def consultar_convotaria(cog_convo, db_, tipe_, ejecucion) -> str:
    """Una sola convocatoria: un lote de 1 (ver procesar_lote)."""
    codigo = str(cog_convo)
    return procesar_lote([codigo], db_, tipe_, ejecucion)[codigo]


def procesar_lote(codigos, db: Database, tipe, ejecucion, *, pausa=0,
                  dormir=time.sleep, ritmo=None) -> dict:
    """Pide a BDNS el detalle de cada convocatoria (de una en una) y guarda
    las canónicas por fases, con una sentencia por fase para todo el lote.
    Los códigos deben venir sin repetir (procesar_convocatorias lo asegura).

    Fases: 0 filtro de existentes (solo 'Recientes'), 1 descarga, 1b atajo
    «sin cambios» (huella de BDNS igual a la guardada: no se escribe nada), 2
    preparación (fechas, órgano, catálogos), 3 UPSERT, 4 documentos, 4b
    anuncios, 5 scoring, 6 embedding, 7 cierre de errores, 8 anotación
    (revisada_at de todo lo pedido a BDNS y huella de lo completo). Si la
    sentencia de una fase falla, esa fase se repite convocatoria a
    convocatoria (_fase): solo la que falla queda registrada con su etapa.
    Las que fallan en la 2, 3 o 4 no guardan anuncios, ni se puntúan ni se
    embeben; un fallo de anuncios no impide el scoring ni el embedding, y un
    fallo de scoring no impide el embedding.

    Devuelve {codigo: resultado}:
    - 'ok': guardada con anuncios, puntuada y con embedding; o sin cambios en
      BDNS desde la última vez que se procesó entera; o, en 'Recientes',
      omitida porque ya existía (no se pide ni se escribe nada);
    - 'no_canonica': tipo no canónico, no se guarda (no es un error);
    - 'no_existe': BDNS respondió 204 (no es un error);
    - 'error': otro estado HTTP, excepción en los 5 intentos, o fallo al
      guardar (con sus anuncios), puntuar o calcular el embedding. Queda
      registrado.

    Cierra los errores pendientes según el resultado (ver
    keywords/registro_errores.py): 'resuelto' si todo fue bien, 'descartado'
    si ya no hay nada que procesar.
    """
    codigos = [str(c) for c in codigos]
    ritmo = ritmo or _Ritmo(pausa, dormir)
    resultados = {}

    # 0. Recientes: no se pide a BDNS lo que ya está guardado.
    pendientes = codigos
    if tipe == 'Recientes' and codigos:
        try:
            existentes = {f[0] for f in db.query(
                "SELECT codigo_bdns FROM convocatorias WHERE codigo_bdns = ANY(%s)",
                data=(codigos,)) or []}
        except Exception as e:
            # Como antes, un fallo al comprobar si existe es un error de upsert.
            for c in codigos:
                ejecucion.registrar('upsert', e, codigo_bdns=c)
            return {c: 'error' for c in codigos}
        resultados.update({c: 'ok' for c in codigos if c in existentes})
        pendientes = [c for c in codigos if c not in existentes]

    # 1. Descarga, de una en una.
    convs = []
    for c in pendientes:
        ritmo.antes_de_pedir()
        resultado, dat = _descargar(c, ejecucion)
        if dat is None:
            resultados[c] = resultado
        else:
            convs.append(_Conv(c, dat))

    # 1b. Sin cambios en BDNS: no se reescribe nada (ni scoring, ni V9, ni embedding).
    iguales = _sin_cambios(db, convs)
    sin_cambios = [c for c in convs if c.id in iguales]
    cambiadas = [c for c in convs if c.id not in iguales]
    if convs:
        print(f'[lote] sin cambios: {len(sin_cambios)} de {len(convs)}', flush=True)

    # 2. Preparación en Python (solo va a la base de datos para crear un
    #    órgano o un elemento de catálogo que no estaba en la caché).
    preparadas = []
    for conv in cambiadas:
        try:
            conv.fila = _fila_upsert(conv.dat, db)
            preparadas.append(conv)
        except Exception as e:
            ejecucion.registrar('upsert', e, codigo_bdns=conv.codigo,
                                convocatoria_id=_id_si_existe(db, conv.id))

    # 3-6. Guardado por fases. id para registrar un error de upsert: solo si
    # la fila existe (la FK rechazaría uno nuevo).
    def id_upsert(conv):
        return _id_si_existe(db, conv.id)

    guardadas = _fase('upsert', preparadas, lambda xs: _upsert(db, xs), ejecucion,
                      conv_id=id_upsert)
    guardadas = _fase('upsert', guardadas, lambda xs: _guardar_documentos(db, xs), ejecucion,
                      nombre='documentos', conv_id=id_upsert)
    con_anuncios = _fase('anuncio', guardadas, lambda xs: _guardar_anuncios(db, xs), ejecucion)
    puntuadas = _fase('scoring', guardadas, lambda xs: _puntuar(db, xs), ejecucion)
    embebidas = _fase('embedding', guardadas, lambda xs: _embeber(db, xs), ejecucion)

    completas = (({id(c) for c in con_anuncios} & {id(c) for c in puntuadas}
                  & {id(c) for c in embebidas}) | {id(c) for c in sin_cambios})
    for conv in convs:
        resultados[conv.codigo] = 'ok' if id(conv) in completas else 'error'

    # 7. Cierre de errores.
    ejecucion.cerrar_pendientes(
        [c for c in pendientes if resultados[c] in ('no_existe', 'no_canonica')], 'descartado')
    # _guardar_documentos acaba de borrar los documentos que BDNS ya no lista.
    ejecucion.descartar_documentos_borrados([c.id for c in guardadas])
    ejecucion.cerrar_pendientes(
        [c.codigo for c in convs if resultados[c.codigo] == 'ok'], 'resuelto')

    # 8. Anotación: revisada_at de todo lo pedido a BDNS; huella solo de lo completo.
    _anotar(db, pendientes, {c.codigo: c.hash for c in convs if id(c) in completas}, ejecucion)

    return {c: resultados[c] for c in codigos}


def _descargar(codigo: str, ejecucion):
    """Detalle de una convocatoria en BDNS: 5 intentos, timeout de 60 s.
    Devuelve ('ok', dat) si es canónica y (resultado, None) si no: 'error'
    (registrado como 'descarga'), 'no_existe' (204) o 'no_canonica'."""
    response, ultimo_error = None, None
    for _ in range(_INTENTOS_DESCARGA):
        try:
            response = requests.get(url=f'{URLAPI}convocatorias',
                                    params={'numConv': codigo}, timeout=60)
            break
        except Exception as e:
            ultimo_error = e
    if response is None:
        ejecucion.registrar('descarga', ultimo_error, codigo_bdns=codigo,
                            contexto={'intentos': _INTENTOS_DESCARGA})
        return 'error', None

    if response.status_code == 204:
        return 'no_existe', None
    if response.status_code != 200:
        ejecucion.registrar('descarga', f'BDNS respondió {response.status_code}',
                            tipo_error=f'HTTP {response.status_code}',
                            http_status=response.status_code, codigo_bdns=codigo)
        return 'error', None

    try:
        dat = response.json()
        tipo_convocatoria = dat['tipoConvocatoria']
    except Exception as e:
        ejecucion.registrar('descarga', e, codigo_bdns=codigo, http_status=200)
        return 'error', None
    if tipo_convocatoria not in TIPOS_CANONICOS:
        return 'no_canonica', None
    return 'ok', dat


def _id_si_existe(db: Database, conv_id):
    """convocatoria_id para registrar un error de UPSERT: solo si la fila
    existe (la FK rechazaría un id nuevo y el error no se guardaría)."""
    if conv_id is None:
        return None
    try:
        return conv_id if db.query("SELECT 1 FROM convocatorias WHERE id = %s",
                                   data=(conv_id,)) else None
    except Exception:
        return None
