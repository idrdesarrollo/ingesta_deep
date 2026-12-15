"""Registro de errores de procesamiento en la tabla errores_procesamiento.

Es el ÚNICO sitio que escribe en esa tabla. Cada tarea crea una
`Ejecucion(db, '<tarea>')` al empezar, la pasa hacia abajo y al terminar
imprime `ejecucion.resumen()`.

Regla de oro: registrar nunca interrumpe el proceso. Si el INSERT (o un
cierre) falla -p. ej. la base de datos no responde o falta la migración 010-
el error original y el fallo se escriben por stderr y la tarea sigue.

`db` es un keywords.db.Database en autocommit: el INSERT del error es
independiente de la sentencia que falló y no lo deshace un rollback ajeno.

Etapas (ver migrations/010_errores_procesamiento.sql):
- reprocesables por convocatoria: descarga, upsert, anuncio, scoring,
  embedding. Las cierra cualquier tarea que vuelva a procesar la convocatoria.
  anuncio: fallo al guardar los anuncios de BDNS (migración 017).
- documento: fallo de un PDF. Lo cierra la ingesta de documentos al
  procesarlo, o el borrado del documento (pasa a 'descartado').
- bloque: fallo al clasificar un fragmento con el LLM (clasificarBloques.py;
  contexto.chunk_id). Lo cierra la pasada que lo clasifica, o el borrado del
  fragmento (pasa a 'descartado'). Necesita la migración 012.
- resumen: fallo al generar (o rehacer) el título y el resumen de una
  convocatoria con el LLM (resumirConvocatorias.py). Lo cierra la ejecución
  que la deja resumida con la huella al día. Necesita la migración 013.
- objetivo: fallo al completar el objetivo (migración 016).
- no reprocesables: listado, cierre, historial_v9, bloque, resumen, objetivo.

Solo depende de la biblioteca estándar y de keywords/db.py: la imagen docker
de la ingesta de documentos también lo copia.
"""
import json
import sys
import traceback
import uuid

# Tope de errores 'documento' pendientes a partir del cual la ingesta deja de
# intentar un documento. Lo comparten ingest_documentos.py y
# reprocesarErrores.py: un solo tope que mantener.
MAX_INTENTOS_DOCUMENTO = 3

ETAPAS_REPROCESABLES = ('descarga', 'upsert', 'anuncio', 'scoring', 'embedding')

_MAX_CARACTERES = 8000

_SQL_INSERT = '''
    INSERT INTO errores_procesamiento (
        ejecucion_id, tarea, etapa, codigo_bdns, convocatoria_id, documento_id,
        tipo_error, http_status, mensaje, traza, contexto
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CAST(%s AS jsonb))
'''

# Prefijo común de los cierres: solo toca filas pendientes, así cerrar es
# idempotente aunque dos tareas cierren los mismos errores a la vez.
_SQL_CERRAR = '''
    UPDATE errores_procesamiento e
    SET estado = %s, cerrado_at = NOW(), cerrado_por_ejecucion = %s
    WHERE e.estado = 'pendiente'
'''


class Ejecucion:
    def __init__(self, db, tarea: str):
        self.db = db
        self.tarea = tarea
        self.id = str(uuid.uuid4())
        self.errores = 0

    # ── Registro ─────────────────────────────────────────────────────────
    def registrar(self, etapa: str, error, *, codigo_bdns=None, convocatoria_id=None,
                  documento_id=None, http_status=None, tipo_error=None,
                  contexto=None) -> None:
        """Guarda un error. `error` es una excepción (tipo_error y traza salen
        de ella) o un texto (entonces tipo_error es obligatorio). Nunca lanza."""
        self.errores += 1
        try:
            if isinstance(error, BaseException):
                tipo = tipo_error or type(error).__name__
                mensaje = str(error) or tipo
                traza = ''.join(traceback.format_exception(type(error), error,
                                                           error.__traceback__))
            else:
                if not tipo_error:
                    raise ValueError('registrar() con un texto necesita tipo_error')
                tipo, mensaje, traza = tipo_error, str(error), None

            self.db.query(_SQL_INSERT, data=(
                self.id, self.tarea, etapa,
                str(codigo_bdns) if codigo_bdns is not None else None,
                convocatoria_id, documento_id,
                tipo, http_status, _truncar(mensaje), _truncar(traza),
                json.dumps(contexto or {}, ensure_ascii=False, default=str),
            ))
        except Exception as fallo:
            _a_stderr(f'no se pudo registrar el error [{etapa}] '
                      f'(codigo_bdns={codigo_bdns}, documento_id={documento_id}): '
                      f'{error!r}; fallo al registrar: {fallo!r}')

    # ── Cierres ──────────────────────────────────────────────────────────
    def cerrar_pendientes(self, codigos_bdns, estado: str) -> int:
        """Cierra los pendientes de las etapas reprocesables de una lista de
        convocatorias (codigo_bdns), en una sentencia. Con 'descartado' (la
        convocatoria ya no existe o no es canónica) también los de
        'documento': ya no hay nada que procesar. Con 'resuelto' NO toca
        'documento': re-guardar no arregla un PDF. Lista vacía: no hace nada."""
        codigos = [str(c) for c in codigos_bdns]
        if not codigos:
            return 0
        etapas = list(ETAPAS_REPROCESABLES)
        if estado == 'descartado':
            etapas.append('documento')
        return self._cerrar(
            _SQL_CERRAR + ' AND e.codigo_bdns = ANY(%s) AND e.etapa = ANY(%s) RETURNING e.id',
            (estado, self.id, codigos, etapas))

    def cerrar_documento(self, documento_id) -> int:
        """La ingesta procesó el documento: sus errores pasan a 'resuelto'."""
        return self._cerrar(
            _SQL_CERRAR + " AND e.etapa = 'documento' AND e.documento_id = %s RETURNING e.id",
            ('resuelto', self.id, documento_id))

    def descartar_documentos_borrados(self, convocatoria_ids=None) -> int:
        """Pasa a 'descartado' los pendientes de 'documento' cuyo documento ya
        no existe (BDNS dejó de listarlo y datBBDD lo borró). Con una lista de
        convocatoria_ids, solo para esas (lista vacía: no hace nada); sin
        argumento, para todas las convocatorias."""
        sql = _SQL_CERRAR + '''
              AND e.etapa = 'documento'
              AND e.documento_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM documentos d WHERE d.id = e.documento_id)'''
        data = ('descartado', self.id)
        if convocatoria_ids is not None:
            ids = list(convocatoria_ids)
            if not ids:
                return 0
            sql += ' AND e.convocatoria_id = ANY(%s)'
            data += (ids,)
        return self._cerrar(sql + ' RETURNING e.id', data)

    def resolver_documentos_con_chunks(self) -> int:
        """Pasa a 'resuelto' los pendientes de 'documento' cuyo documento ya
        tiene chunks (la ingesta los guardó pero falló al cerrar el error)."""
        return self._cerrar(
            _SQL_CERRAR + '''
              AND e.etapa = 'documento'
              AND EXISTS (SELECT 1 FROM documento_chunks dc WHERE dc.documento_id = e.documento_id)
              RETURNING e.id''',
            ('resuelto', self.id))

    def cerrar_historial(self, convocatoria_id) -> int:
        """resolverHistorial.py calculó V9: sus errores 'historial_v9' se resuelven."""
        return self._cerrar(
            _SQL_CERRAR + " AND e.etapa = 'historial_v9' AND e.convocatoria_id = %s RETURNING e.id",
            ('resuelto', self.id, convocatoria_id))

    def resolver_bloques(self) -> int:
        """Cierra los pendientes de 'bloque': 'resuelto' si el fragmento ya tiene
        bloque, 'descartado' si ya no existe (se reprocesó su documento)."""
        resueltos = self._cerrar(
            _SQL_CERRAR + '''
              AND e.etapa = 'bloque'
              AND EXISTS (SELECT 1 FROM documento_chunks dc
                          WHERE dc.id = (e.contexto->>'chunk_id')::bigint AND dc.bloque IS NOT NULL)
              RETURNING e.id''',
            ('resuelto', self.id))
        return resueltos + self._cerrar(
            _SQL_CERRAR + '''
              AND e.etapa = 'bloque'
              AND NOT EXISTS (SELECT 1 FROM documento_chunks dc
                              WHERE dc.id = (e.contexto->>'chunk_id')::bigint)
              RETURNING e.id''',
            ('descartado', self.id))

    def resolver_resumenes(self, sql_huella: str) -> int:
        """resumirConvocatorias.py: los pendientes de 'resumen' cuya convocatoria
        ya tiene título y la huella de sus datos clave al día se resuelven.
        `sql_huella` es resumen.SQL_HUELLA (alias c): este módulo no importa
        keywords/resumen.py (va en la imagen docker). Solo con título no basta:
        un fallo al rehacer una ya resumida se cerraría en la misma ejecución y
        nunca llegaría al tope de intentos."""
        return self._cerrar(
            _SQL_CERRAR + f'''
              AND e.etapa = 'resumen'
              AND EXISTS (SELECT 1 FROM convocatorias c
                          WHERE c.id = e.convocatoria_id AND c.titulo IS NOT NULL
                            AND c.resumen_huella = {sql_huella})
              RETURNING e.id''',
            ('resuelto', self.id))

    def resolver_objetivos(self, bloques) -> int:
        """resumirConvocatorias.py: los pendientes de 'objetivo' cuya
        convocatoria ya tiene un objetivo definitivo: de las bases, o de BDNS
        sin fragmentos de `bloques` (resumen.BLOQUES_ENTRADA) que citar."""
        return self._cerrar(
            _SQL_CERRAR + '''
              AND e.etapa = 'objetivo'
              AND EXISTS (SELECT 1 FROM convocatorias c
                          WHERE c.id = e.convocatoria_id
                            AND (c.objetivo_origen = 'bases'
                                 OR (c.objetivo IS NOT NULL
                                     AND NOT EXISTS (SELECT 1 FROM documento_chunks dc
                                                     WHERE dc.convocatoria_id = c.id
                                                       AND dc.bloque = ANY(%s)))))
              RETURNING e.id''',
            ('resuelto', self.id, list(bloques)))

    def resolver_procedimientos(self) -> int:
        """RETIRADO (2026-12-14) con sugerirProcedimiento.py, que ya no se ejecuta.

        sugerirProcedimiento.py: los pendientes de 'procedimiento' cuya
        convocatoria tiene una sugerencia guardada DESPUÉS del error. Que tenga
        alguna no basta: un fallo al reclasificar una que ya tenía sugerencia
        se cerraría solo y nunca llegaría al tope de intentos."""
        return self._cerrar(
            _SQL_CERRAR + '''
              AND e.etapa = 'procedimiento'
              AND EXISTS (SELECT 1 FROM convocatoria_procedimiento p
                          WHERE p.convocatoria_id = e.convocatoria_id
                            AND p.updated_at > e.created_at)
              RETURNING e.id''',
            ('resuelto', self.id))

    def _cerrar(self, sql: str, data: tuple) -> int:
        """Devuelve cuántos errores cerró (0 si el UPDATE falla: nunca lanza)."""
        try:
            return len(self.db.query(sql, data=data) or [])
        except Exception as fallo:
            _a_stderr(f'no se pudieron cerrar errores ({data[0]}): {fallo!r}')
            return 0

    # ── Resumen ──────────────────────────────────────────────────────────
    def resumen(self) -> str:
        return f'ejecución {self.id}: {self.errores} errores registrados'


def _truncar(texto):
    return texto[:_MAX_CARACTERES] if texto is not None else None


def _a_stderr(texto: str) -> None:
    try:
        print(f'[registro_errores] {texto}', file=sys.stderr, flush=True)
    except Exception:
        pass
