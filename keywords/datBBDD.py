import time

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
        organo_id              = EXCLUDED.organo_id,
        descripcion            = EXCLUDED.descripcion,
        tipo_convocatoria      = EXCLUDED.tipo_convocatoria,
        presupuesto_total      = EXCLUDED.presupuesto_total,
        fecha_inicio_solicitud = EXCLUDED.fecha_inicio_solicitud,
        fecha_fin_solicitud    = EXCLUDED.fecha_fin_solicitud,
        fecha_inicio_origen    = EXCLUDED.fecha_inicio_origen,
        fecha_fin_origen       = EXCLUDED.fecha_fin_origen,
        text_inicio            = EXCLUDED.text_inicio,
        text_fin               = EXCLUDED.text_fin,
        abierto_indefinido     = EXCLUDED.abierto_indefinido,
        estado_vigencia        = EXCLUDED.estado_vigencia,
        sectores_ids           = EXCLUDED.sectores_ids,
        regiones_ids           = EXCLUDED.regiones_ids,
        beneficiarios_ids      = EXCLUDED.beneficiarios_ids,
        instrumentos_ids       = EXCLUDED.instrumentos_ids,
        objetivos_ids          = EXCLUDED.objetivos_ids,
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


class _Conv:
    """Una convocatoria canónica descargada, a lo largo de las fases."""
    __slots__ = ('codigo', 'dat', 'fila')

    def __init__(self, codigo: str, dat: dict):
        self.codigo = codigo          # el código pedido a BDNS
        self.dat = dat
        self.fila = None              # valores del UPSERT (fase 2)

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


def select_convocatorias_abiertas(db: Database):
    return db.query(
        "SELECT codigo_bdns, id FROM convocatorias "
        "WHERE estado_vigencia IN ('Abierta', 'Pendiente', 'Indefinida')"
    )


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

    Fases: 0 filtro de existentes (solo 'Recientes'), 1 descarga, 2
    preparación (fechas, órgano, catálogos), 3 UPSERT, 4 documentos, 5
    scoring, 6 embedding, 7 cierre de errores. Si la sentencia de una fase
    falla, esa fase se repite convocatoria a convocatoria (_fase): solo la
    que falla queda registrada con su etapa. Las que fallan en la 2, 3 o 4
    no se puntúan ni se embeben; un fallo de scoring no impide el embedding.

    Devuelve {codigo: resultado}:
    - 'ok': guardada, puntuada y con embedding (o, en 'Recientes', omitida
      porque ya existía: no se pide ni se escribe nada);
    - 'no_canonica': tipo no canónico, no se guarda (no es un error);
    - 'no_existe': BDNS respondió 204 (no es un error);
    - 'error': otro estado HTTP, excepción en los 5 intentos, o fallo al
      guardar, puntuar o calcular el embedding. Queda registrado.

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

    # 2. Preparación en Python (solo va a la base de datos para crear un
    #    órgano o un elemento de catálogo que no estaba en la caché).
    preparadas = []
    for conv in convs:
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
    puntuadas = _fase('scoring', guardadas, lambda xs: _puntuar(db, xs), ejecucion)
    embebidas = _fase('embedding', guardadas, lambda xs: _embeber(db, xs), ejecucion)

    completas = {id(c) for c in puntuadas} & {id(c) for c in embebidas}
    for conv in convs:
        resultados[conv.codigo] = 'ok' if id(conv) in completas else 'error'

    # 7. Cierre de errores.
    ejecucion.cerrar_pendientes(
        [c for c in pendientes if resultados[c] in ('no_existe', 'no_canonica')], 'descartado')
    # _guardar_documentos acaba de borrar los documentos que BDNS ya no lista.
    ejecucion.descartar_documentos_borrados([c.id for c in guardadas])
    ejecucion.cerrar_pendientes(
        [c.codigo for c in convs if resultados[c.codigo] == 'ok'], 'resuelto')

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
