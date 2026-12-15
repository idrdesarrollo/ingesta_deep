@echo off
rem =============================================================================
rem  Proceso completo de ingesta, en orden:
rem    1. convRecientes.py           convocatorias desde la última guardada (-2 días) hasta hoy
rem    2. reprocesarErrores.py       vuelve a pedir a BDNS las convocatorias con errores pendientes
rem    3. updateInfo.py              revisión en BDNS de las guardadas según su cadencia
rem                                  (Abierta/Pendiente a diario, Indefinida/SinDatos y Cerradas
rem                                  recientes con fin calculado cada 7 días, el resto cada 30)
rem    4. updateConvoca.py           recalcula estado de vigencia (Abierta/Pendiente/Cerrada)
rem    5. resolverHistorial.py       resuelve V9 (historial BDNS) pendiente
rem    6. docker: ingesta            documentos -> documento_chunks (ingest_documentos.py)
rem    7. clasificarBloques.py       bloque de la ficha de los fragmentos nuevos (Ollama local)
rem    8. resumirConvocatorias.py    título, resumen y objetivo de las nuevas, y rehace los de
rem                                  las que cambiaron sus datos clave (LLM de la estandarización)
rem    9. estandarizarConvocatorias  fichas con LLM de las pendientes
rem
rem  sugerirProcedimiento.py ya no se ejecuta (desde 2026-12-14): la plataforma IDR asigna
rem  el procedimiento. Su paso está comentado más abajo, sin borrar.
rem
rem  Si un paso falla, se detiene y no ejecuta los siguientes (del 8 al 9 dependen del 6).
rem  Excepciones (avisan, código 0; lo pendiente se recoge al día siguiente):
rem  paso 7 con Ollama apagado y paso 8 con OpenRouter sin responder. Los pasos 2 y 3
rem  registran el fallo de cada convocatoria y siguen: solo paran si no pueden trabajar.
rem  Devuelve el código de salida del paso que falló (0 si todo fue bien).
rem
rem  Uso:  ejecutar_ingesta.bat                 (al terminar espera una tecla para
rem                                            que la ventana no se cierre sola)
rem        ejecutar_ingesta.bat --sin-pausa     (Programador de tareas: sin espera)
rem        ejecutar_ingesta.bat --sin-pausa > logs\ingesta.log 2>&1   (guardar salida)
rem =============================================================================
setlocal
set "PAUSAR=1"
if /i "%~1"=="--sin-pausa" set "PAUSAR="
chcp 65001 >nul
set "PYTHONUTF8=1"

set "PROYECTO=%~dp0"
set "PYTHON=%PROYECTO%.venv\Scripts\python.exe"
rem Paso 9: máximo de convocatorias enviadas al LLM (cada una tiene coste).
set "LIMITE_ESTANDARIZACION=20"
rem Paso 7: máximo de fragmentos que clasifica el LLM por ejecución (~3,8 por
rem segundo en la RTX 4060: 10000 son unos 45 min).
set "LIMITE_BLOQUES=10000"
rem Paso 7: solo fragmentos con id mayor que este. Los anteriores (154940 = máximo
rem al aplicar la migración 011) los rellena aparte clasificarBloques.py, en
rem pasadas que se aprueban una a una. Ponlo a 0 cuando acabe ese relleno.
set "BLOQUES_DESDE_ID=0"
rem Paso 8: solo convocatorias que entraron en la base (created_at) desde esta
rem fecha. Es el día anterior al despliegue (incluye las de ayer) y NO se cambia
rem después: las convocatorias anteriores no se resumen nunca.
set "RESUMEN_DESDE=2026-11-11"
rem Paso 8: máximo de convocatorias que envía al LLM por ejecución, sumando las pasadas
rem de cambios, objetivo y nuevas (~0,0012 $ cada una: 1000 son ~1,2 $ como mucho).
set "LIMITE_RESUMEN=1000"
rem RETIRADO (2026-12-14, la plataforma IDR asigna el procedimiento): máximo de
rem convocatorias que enviaba sugerirProcedimiento.py a Jev por ejecución.
rem set "LIMITE_PROCEDIMIENTOS=2000"
rem Paso 2: máximo de convocatorias que reprocesa por ejecución (las de error más antiguo).
set "LIMITE_REPROCESO=200"
rem Paso 3: máximo de convocatorias que revisa en BDNS por ejecución (primero las del
rem grupo diario; 0,5 s de pausa entre peticiones). Medido el 2026-11-24: ~1,9 s por
rem convocatoria cambiada (UPSERT, anuncios, scoring y embedding) y ~1 s sin cambios.
rem 2000 son ~1 h los primeros días (nada tiene huella aún: ~8.300 por revisar) y
rem ~35 min después, cuando casi todas salen "sin cambios".
set "LIMITE_REVISION=2000"

cd /d "%PROYECTO%"
if not exist "%PYTHON%" (
    echo [ERROR] No existe el entorno virtual: "%PYTHON%"
    set "CODIGO=1"
    goto :salir
)

echo [%date% %time%] ===== INICIO PROCESO DE INGESTA =====

call :inicio "1/9 convRecientes"
"%PYTHON%" convRecientes.py || goto :fallo

rem Después de la carga y antes del resto: lo reprocesado pasa por los pasos siguientes.
call :inicio "2/9 reprocesarErrores"
"%PYTHON%" reprocesarErrores.py --limite %LIMITE_REPROCESO% || goto :fallo

rem Antes de updateConvoca: lo que cambie en BDNS (fechas) entra en el recálculo de vigencia.
call :inicio "3/9 updateInfo"
"%PYTHON%" updateInfo.py --limite %LIMITE_REVISION% || goto :fallo

call :inicio "4/9 updateConvoca"
"%PYTHON%" updateConvoca.py || goto :fallo

call :inicio "5/9 resolverHistorial"
"%PYTHON%" resolverHistorial.py || goto :fallo

call :inicio "6/9 Docker ingesta de documentos"
docker info >nul 2>&1 || (
    echo [ERROR] Docker no responde: arranca Docker Desktop.
    goto :fallo
)
docker compose -f "%PROYECTO%docker-compose.yml" run --rm ingesta || goto :fallo

rem Después de la ingesta: comparte la GPU con ella y ya ha terminado.
call :inicio "7/9 clasificarBloques"
"%PYTHON%" clasificarBloques.py --pasada diaria --desde-id %BLOQUES_DESDE_ID% --limite %LIMITE_BLOQUES% || goto :fallo

rem Después de clasificarBloques: usa los bloques de los fragmentos. Primero rehace
rem título, resumen y objetivo de las que cambiaron sus datos clave; después completa
rem el objetivo de las ya resumidas cuyas bases han llegado, y al final las nuevas. Código 1 si OpenRouter rechaza la clave o no hay crédito.
call :inicio "8/9 resumirConvocatorias"
"%PYTHON%" resumirConvocatorias.py --desde %RESUMEN_DESDE% --limite %LIMITE_RESUMEN% || goto :fallo

rem RETIRADO (2026-12-14): la plataforma IDR asigna el procedimiento al hacer el matching.
rem Paso comentado, no borrado; para volver a activarlo, quitar los rem de estas dos líneas
rem y de LIMITE_PROCEDIMIENTOS (necesita PLATAFORMA_DB_* en .env), renumerar los pasos y
rem volver a aplicar la migración 018 (la 019 quitó la tabla convocatoria_procedimiento).
rem call :inicio "9/10 sugerirProcedimiento"
rem "%PYTHON%" sugerirProcedimiento.py --limite %LIMITE_PROCEDIMIENTOS% || goto :fallo

call :inicio "9/9 estandarizarConvocatorias"
"%PYTHON%" estandarizarConvocatorias.py --pendientes --limite %LIMITE_ESTANDARIZACION% || goto :fallo

echo.
echo [%date% %time%] ===== PROCESO COMPLETADO =====
set "CODIGO=0"
goto :salir


:inicio
set "PASO=%~1"
echo.
echo [%date% %time%] ----- %PASO% -----
exit /b 0


:fallo
set "CODIGO=%ERRORLEVEL%"
if "%CODIGO%"=="0" set "CODIGO=1"
echo.
echo [%date% %time%] ===== FALLO en el paso %PASO% (codigo %CODIGO%) =====
echo Los pasos siguientes no se han ejecutado.
goto :salir


:salir
if defined PAUSAR (
    echo.
    pause
)
exit /b %CODIGO%
