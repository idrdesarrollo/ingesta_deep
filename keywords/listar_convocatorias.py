import requests

URLAPI = 'https://www.infosubvenciones.es/bdnstrans/api'


def traer_convocatorias(params, ejecucion):
    """Códigos de las convocatorias del listado paginado de BDNS.

    Una página que falla se registra (etapa 'listado', con los parámetros y
    la página en contexto) y se sigue con las demás. Si falla la primera
    petición se registra y se devuelve [] (la tarea termina sin procesar
    nada). Nunca lanza.
    """
    params['regiones'] = [x for x in range(1, 88)]
    list_convotorias = []

    data = _pedir_pagina(params, None, ejecucion)
    if data is None:
        return list_convotorias
    try:
        pages = int(data["totalPages"])
    except Exception as e:
        _registrar(ejecucion, e, params, None)
        return list_convotorias

    # Páginas 0 .. totalPages-1 (BDNS numera desde 0).
    for Page_ in range(pages):
        params['page'] = Page_
        data = _pedir_pagina(params, Page_, ejecucion)
        if data is None:
            continue
        try:
            for item in data["content"]:
                list_convotorias.append(item["numeroConvocatoria"])
        except Exception as e:
            _registrar(ejecucion, e, params, Page_)
    print(f"Listado: {len(list_convotorias)} convocatorias")
    return list_convotorias


def _pedir_pagina(params, pagina, ejecucion):
    """JSON de una petición del listado, o None si falló (ya registrado)."""
    try:
        response = requests.get(f'{URLAPI}/convocatorias/busqueda', params=params, timeout=60)
        if response.status_code != 200:
            _registrar(ejecucion, f'BDNS respondió {response.status_code}', params, pagina,
                       tipo_error=f'HTTP {response.status_code}',
                       http_status=response.status_code)
            return None
        return response.json()
    except Exception as e:
        _registrar(ejecucion, e, params, pagina)
        return None


def _registrar(ejecucion, error, params, pagina, **kwargs):
    print(f"Error en el listado (página {pagina}): {error}")
    ejecucion.registrar('listado', error, contexto={'params': dict(params), 'pagina': pagina},
                        **kwargs)
