"""Revisión en BDNS: vuelve a pedir las convocatorias guardadas según su cadencia.

Recoge lo que BDNS publica o corrige después de la carga (fechas de plazo,
bases reguladoras, anuncios...). Cadencia por convocatoria, según su estado y
su última revisión (convocatorias.revisada_at; datBBDD._SQL_GRUPO):
- grupo 1, cada día: Abierta y Pendiente;
- grupo 2, cada 7 días: Indefinida, SinDatos y las Cerradas de los últimos
  90 días cuyo fin calculó el robot (fecha_fin_origen calculada o texto);
- grupo 3, cada 30 días: el resto de Cerradas.
Las nunca revisadas tocan siempre. Con el tope (--limite), primero el grupo 1
y dentro de cada grupo la revisión más antigua. No hay lógica de calendario:
el .bat corre a diario y cada convocatoria lleva su propia fecha.

Cada una se pide a BDNS y se guarda por el mismo camino que la carga
(datBBDD.procesar_convocatorias, modo 'UPDATE'), con PAUSA_SEGUNDOS entre
peticiones. Si BDNS no ha cambiado nada (huella bdns_hash igual), no se
reescribe nada. Se marca 'Cerrada' solo si BDNS dice que ya no existe (204) o
que no es canónica; si BDNS falla, no se toca su estado: el error queda en
errores_procesamiento para reprocesarErrores.py. Toda convocatoria pedida
queda con revisada_at, también con error.

Código de salida: 0; 1 si no se pudo seleccionar o --codigo no existe. Los
errores por convocatoria no paran el .bat.

Uso:
    python updateInfo.py                    # hasta 2000 convocatorias
    python updateInfo.py --dry-run          # recuento por grupo y lista, sin BDNS ni escribir
    python updateInfo.py --codigo 934425    # solo esa, toque o no por cadencia
    python updateInfo.py --limite 50
"""
import argparse
import sys
from collections import Counter

from keywords import datBBDD
from keywords.registro_errores import Ejecucion

TAREA = 'updateInfo'
LIMITE = 2000
PAUSA_SEGUNDOS = 0.5            # entre peticiones a BDNS, como reprocesarErrores.py
GRUPOS = {1: 'diario (Abierta/Pendiente)',
          2: 'semanal (Indefinida/SinDatos/Cerradas recientes con fin calculado)',
          3: 'mensual (resto de Cerradas)'}


def _seleccionar(db, codigo, limite):
    if codigo:
        return datBBDD.select_convocatoria_por_codigo(db, codigo)
    return datBBDD.select_convocatorias_a_revisar(db, limite)


def _por_grupo(conteo) -> str:
    return ' · '.join(f'grupo {g} {GRUPOS[g]}: {conteo.get(g, 0)}' for g in GRUPOS)


def updateInfo(*, limite=LIMITE, codigo=None, dry_run=False) -> int:
    db = datBBDD.conect_database()
    ejecucion = None if dry_run else Ejecucion(db, TAREA)
    try:
        try:
            filas = _seleccionar(db, codigo, limite)
        except Exception as e:
            if ejecucion:
                ejecucion.registrar('cierre', e, contexto={'fase': 'seleccion'})
            print(f'[ERROR] No se pudo seleccionar qué revisar: {e!r}')
            return 1
        if codigo and not filas:
            print(f'[ERROR] La convocatoria {codigo} no está guardada.')
            return 1

        seleccion = Counter(f['grupo'] for f in filas)
        if dry_run:
            if not codigo:
                print(f'Tocan revisar hoy: {_por_grupo(datBBDD.contar_convocatorias_a_revisar(db))}')
            print(f'[dry-run] Se revisarían {len(filas)} (tope {limite}): {_por_grupo(seleccion)}')
            for f in filas:
                print(f"  · {f['codigo_bdns']} grupo {f['grupo']} {f['estado_vigencia']} "
                      f"revisada {f['revisada_at'] or 'nunca'}")
            return 0

        print(f'Convocatorias a revisar: {len(filas)} · {_por_grupo(seleccion)}', flush=True)
        resultados = datBBDD.procesar_convocatorias(
            [str(f['codigo_bdns']) for f in filas], db, 'UPDATE', ejecucion,
            pausa=PAUSA_SEGUNDOS)
        for f in filas:
            if resultados.get(str(f['codigo_bdns'])) in ('no_canonica', 'no_existe'):
                try:
                    datBBDD.update_date(db, f['id'])
                except Exception as e:
                    ejecucion.registrar('cierre', e, codigo_bdns=f['codigo_bdns'],
                                        convocatoria_id=f['id'])
        por_resultado = Counter(resultados.get(str(f['codigo_bdns'])) for f in filas)
        print('Resultados: ' + ' · '.join(f'{r}: {n}' for r, n in sorted(por_resultado.items())))
        return 0
    finally:
        if ejecucion:
            print(ejecucion.resumen())
        db.close()


def _positivo(texto: str) -> int:
    n = int(texto)
    if n < 1:
        raise argparse.ArgumentTypeError('debe ser 1 o más')
    return n


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description='Vuelve a pedir a BDNS las convocatorias guardadas según su cadencia.')
    p.add_argument('--limite', type=_positivo, default=LIMITE,
                   help=f'máximo de convocatorias por ejecución (por defecto {LIMITE})')
    p.add_argument('--codigo', help='revisa solo esta convocatoria (codigo_bdns), toque o no')
    p.add_argument('--dry-run', action='store_true',
                   help='recuento por grupo y lista, sin pedir nada a BDNS ni escribir')
    args = p.parse_args(argv)
    return updateInfo(limite=args.limite, codigo=args.codigo, dry_run=args.dry_run)


if __name__ == '__main__':
    sys.exit(main())
