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


def buscar_organo_id(db: Database, nivel1, nivel2, nivel3):
    """Busca o inserta un órgano en la tabla unificada y devuelve su id SERIAL.

    De paso resuelve y persiste id_bdns_nivel3 -el ID numérico que BDNS usa
    para este órgano en su propio catálogo, necesario para /convocatorias/
    busqueda?organos=X en V9- la primera vez que se ve este órgano. Si un
    intento anterior no pudo resolverlo (quedó NULL), lo reintenta aquí
    también: es barato, _get_df_organos() ya está cacheado para esta corrida.
    Así resolverHistorial.py solo hace un JOIN, sin volver a tocar texto de
    organismos ni llamar a /organos.
    """
    n1 = nivel1 or ''
    n2 = nivel2 or ''
    n3 = nivel3 or ''
    result = db.query(
        "SELECT id, id_bdns_nivel3 FROM organos "
        "WHERE nivel1 = %s AND COALESCE(nivel2,'') = %s AND COALESCE(nivel3,'') = %s",
        data=(n1, n2, n3)
    )
    if result:
        organo_id, id_bdns_nivel3 = result[0]
        if id_bdns_nivel3 is None:
            id_bdns_nivel3 = get_id_organo_bdns(nivel3)
            if id_bdns_nivel3 is not None:
                db.query(
                    "UPDATE organos SET id_bdns_nivel3 = %s WHERE id = %s",
                    data=(id_bdns_nivel3, organo_id)
                )
        return organo_id

    tipo = 4
    for n in [nivel3, nivel2, nivel1]:
        if n:
            df_organos = _get_df_organos()
            fila = df_organos[df_organos['organo'] == n]
            if len(fila) > 0:
                tipo = variables_.dict_tipe.get(fila['tipe'].values[0], 4)
                break

    id_bdns_nivel3 = get_id_organo_bdns(nivel3)

    db.query(
        "INSERT INTO organos (nivel1, nivel2, nivel3, tipo, id_bdns_nivel3) "
        "VALUES (%s, %s, %s, %s, %s)",
        data=(n1, nivel2, nivel3, tipo, id_bdns_nivel3)
    )
    result = db.query(
        "SELECT id FROM organos "
        "WHERE nivel1 = %s AND COALESCE(nivel2,'') = %s AND COALESCE(nivel3,'') = %s",
        data=(n1, n2, n3)
    )
    return result[0][0] if result else None


def buscar_o_insertar_catalogo(db: Database, tipo, codigo, nombre):
    """Busca o inserta un item de catálogo y devuelve su id SERIAL."""
    codigo_str = str(codigo)
    result = db.query(
        "SELECT id FROM catalogo_items WHERE tipo = %s AND codigo = %s",
        data=(tipo, codigo_str)
    )
    if result:
        return result[0][0]
    db.query(
        "INSERT INTO catalogo_items (tipo, codigo, nombre) VALUES (%s, %s, %s)",
        data=(tipo, codigo_str, nombre)
    )
    result = db.query(
        "SELECT id FROM catalogo_items WHERE tipo = %s AND codigo = %s",
        data=(tipo, codigo_str)
    )
    return result[0][0] if result else None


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


def _update_documentos(db: Database, dat, conv_id):
    docs = json_documentos(dat.get('documentos') or [], dat['codigoBDNS'])
    if not docs:
        # BDNS ya no lista ningún documento: se borran todos (y sus chunks, en
        # cascada). Solo se llega aquí con un detalle 200 canónico.
        db.query("DELETE FROM documentos WHERE convocatoria_id = %s", data=(conv_id,))
        return
    urls = [d['enlaceDocumento'] for d in docs]

    # 1. Borra SOLO los que ya no vienen de la API (sus chunks caen en cascada: correcto).
    db.query(
        "DELETE FROM documentos WHERE convocatoria_id = %s AND url <> ALL(%s)",
        data=(conv_id, urls)
    )
    # 2. Los que ya existen se dejan intactos: conservan su id y sus chunks.
    for doc in docs:
        db.query(
            """INSERT INTO documentos (convocatoria_id, nombre, url)
               VALUES (%s, %s, %s)
               ON CONFLICT (convocatoria_id, url) DO NOTHING""",
            data=(conv_id, doc['name_document'], doc['enlaceDocumento'])
        )


# ── Operaciones principales de BD ─────────────────────────────────────────────
def databaseInsert(dat, db: Database, tipe, ejecucion):
    """UPSERT de la convocatoria y sus documentos, scoring y embedding.

    Devuelve True si todo fue bien, False si falló el scoring o el embedding
    (cada uno se registra con su etapa y no deshace el UPSERT: la conexión va
    en autocommit) y None si se omitió (modo Recientes con la convocatoria ya
    guardada). Cualquier excepción anterior (fechas, órgano, catálogos,
    UPSERT, documentos) se propaga: consultar_convotaria la registra como
    etapa 'upsert'.
    """
    conv_id = dat['id']

    # En modo Recientes solo insertar si no existe
    if tipe == 'Recientes':
        exists = db.query("SELECT 1 FROM convocatorias WHERE id = %s", data=(conv_id,))
        if exists:
            return None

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


    sectores_ids      = _get_sectores_ids(db, dat.get('sectores', []))
    regiones_ids      = _get_regiones_ids(db, dat.get('regiones', []))
    beneficiarios_ids = _get_beneficiarios_ids(db, dat.get('tiposBeneficiarios', []))
    instrumentos_ids  = _get_instrumentos_ids(db, dat.get('instrumentos', []))
    objetivos_ids     = _get_objetivos_ids(db, dat.get('objetivos', []))

    upsert_sql = '''
        INSERT INTO convocatorias (
            id, codigo_bdns, numero_convocatoria, organo_id,
            descripcion, descripcion_leng, tipo_convocatoria, sede_electronica,
            presupuesto_total, fecha_recepcion,
            fecha_inicio_solicitud, fecha_fin_solicitud,
            text_inicio, text_fin, abierto_indefinido, estado_vigencia,
            bases_reguladoras, url_bases_reguladoras,
            publica_diario_oficial, ayuda_estado,
            finalidad_id, reglamento_id,
            sectores_ids, regiones_ids, beneficiarios_ids,
            instrumentos_ids, objetivos_ids,
            procesada, fuente
        ) VALUES (
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s,
            CAST(%s AS integer[]), CAST(%s AS integer[]),
            CAST(%s AS integer[]), CAST(%s AS integer[]),
            CAST(%s AS integer[]),
            FALSE, 'bdns'
        )
        ON CONFLICT (id) DO UPDATE SET
            codigo_bdns            = EXCLUDED.codigo_bdns,
            organo_id              = EXCLUDED.organo_id,
            descripcion            = EXCLUDED.descripcion,
            tipo_convocatoria      = EXCLUDED.tipo_convocatoria,
            presupuesto_total      = EXCLUDED.presupuesto_total,
            fecha_inicio_solicitud = EXCLUDED.fecha_inicio_solicitud,
            fecha_fin_solicitud    = EXCLUDED.fecha_fin_solicitud,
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

    values = (
        conv_id,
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
        _to_pg_int_array(sectores_ids),
        _to_pg_int_array(regiones_ids),
        _to_pg_int_array(beneficiarios_ids),
        _to_pg_int_array(instrumentos_ids),
        _to_pg_int_array(objetivos_ids),
    )

    db.query(upsert_sql, data=values)
    _update_documentos(db, dat, conv_id)

    # Scoring y embedding, cada uno aislado: un fallo se registra y no impide
    # el siguiente. id_bdns_nivel3 ya se resolvió (y persistió) dentro de
    # buscar_organo_id() más arriba; calcular_y_guardar() no toca BDNS para V9.
    completo = True
    for etapa, modulo in (('scoring', _scorer), ('embedding', _embedder)):
        try:
            modulo.calcular_y_guardar(dat, db)
        except Exception as e:
            ejecucion.registrar(etapa, e, codigo_bdns=dat['codigoBDNS'],
                                convocatoria_id=conv_id)
            completo = False
    return completo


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


def consultar_convotaria(cog_convo, db_, tipe_, ejecucion) -> str:
    """Pide el detalle de una convocatoria a BDNS y, si es canónica, la guarda.

    Devuelve:
    - 'ok': guardada, puntuada y con embedding (o omitida en modo Recientes
      porque ya existía);
    - 'no_canonica': tipo no canónico, no se guarda (no es un error);
    - 'no_existe': BDNS respondió 204 (no es un error);
    - 'error': otro estado HTTP, excepción en los 5 intentos, o fallo al
      guardar, puntuar o calcular el embedding. Queda registrado.

    Cierra los errores pendientes de la convocatoria según el resultado (ver
    keywords/registro_errores.py): 'resuelto' si todo fue bien, 'descartado'
    si ya no hay nada que procesar.
    """
    codigo = str(cog_convo)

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
        return 'error'

    if response.status_code == 204:
        ejecucion.cerrar_pendientes(codigo, 'descartado')
        return 'no_existe'
    if response.status_code != 200:
        ejecucion.registrar('descarga', f'BDNS respondió {response.status_code}',
                            tipo_error=f'HTTP {response.status_code}',
                            http_status=response.status_code, codigo_bdns=codigo)
        return 'error'

    try:
        dat = response.json()
        tipo_convocatoria = dat['tipoConvocatoria']
    except Exception as e:
        ejecucion.registrar('descarga', e, codigo_bdns=codigo, http_status=200)
        return 'error'
    if tipo_convocatoria not in TIPOS_CANONICOS:
        ejecucion.cerrar_pendientes(codigo, 'descartado')
        return 'no_canonica'

    try:
        completo = databaseInsert(dat=dat, db=db_, tipe=tipe_, ejecucion=ejecucion)
    except Exception as e:
        ejecucion.registrar('upsert', e, codigo_bdns=codigo,
                            convocatoria_id=_id_si_existe(db_, dat.get('id')))
        return 'error'

    if completo is None:            # Recientes y ya existía: no se procesó nada
        return 'ok'
    # _update_documentos acaba de borrar los documentos que BDNS ya no lista.
    ejecucion.descartar_documentos_borrados(dat['id'])
    if not completo:
        return 'error'
    ejecucion.cerrar_pendientes(codigo, 'resuelto')
    return 'ok'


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
