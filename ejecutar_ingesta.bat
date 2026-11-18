@echo off
rem =============================================================================
rem  Proceso completo de ingesta, en orden:
rem    1. convRecientes.py           convocatorias desde la última guardada (-2 días) hasta hoy
rem    2. reprocesarErrores.py       vuelve a pedir a BDNS las convocatorias con errores pendientes
rem    3. updateConvoca.py           recalcula estado de vigencia (Abierta/Pendiente/Cerrada)
rem    4. resolverHistorial.py       resuelve V9 (historial BDNS) pendiente
rem    5. docker: ingesta            documentos -> documento_chunks (ingest_documentos.py)
rem    6. clasificarBloques.py       bloque de la ficha de los fragmentos nuevos (Ollama local)
rem    7. resumirConvocatorias.py    título, resumen y objetivo de las nuevas (LLM de la estandarización)
rem    8. estandarizarConvocatorias  fichas con LLM de las pendientes
rem
rem  Si un paso falla, se detiene y no ejecuta los siguientes (el 7 y el 8 dependen del 5).
rem  Excepciones (avisan, código 0; lo pendiente se recoge al día siguiente):
rem  paso 6 con Ollama apagado y paso 7 con OpenRouter sin responder. El paso 2
rem  registra el fallo de cada convocatoria y sigue: solo para si no puede trabajar.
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
rem Máximo de convocatorias enviadas al LLM en el paso 8 (cada una tiene coste).
set "LIMITE_ESTANDARIZACION=20"
rem Paso 6: máximo de fragmentos que clasifica el LLM por ejecución (~3,8 por
rem segundo en la RTX 4060: 10000 son unos 45 min).
set "LIMITE_BLOQUES=10000"
rem Paso 6: solo fragmentos con id mayor que este. Los anteriores (154940 = máximo
rem al aplicar la migración 011) los rellena aparte clasificarBloques.py, en
rem pasadas que se aprueban una a una. Ponlo a 0 cuando acabe ese relleno.
set "BLOQUES_DESDE_ID=0"
rem Paso 7: solo convocatorias que entraron en la base (created_at) desde esta
rem fecha. Es el día anterior al despliegue (incluye las de ayer) y NO se cambia
rem después: las convocatorias anteriores no se resumen nunca.
set "RESUMEN_DESDE=2026-11-11"
rem Paso 7: máximo de convocatorias que envía al LLM por ejecución, sumando la pasada
rem del objetivo y la de nuevas (~0,0012 $ cada una: 1000 son ~1,2 $ como mucho).
set "LIMITE_RESUMEN=1000"
rem Paso 2: máximo de convocatorias que reprocesa por ejecución (las de error más antiguo).
set "LIMITE_REPROCESO=200"

cd /d "%PROYECTO%"
if not exist "%PYTHON%" (
    echo [ERROR] No existe el entorno virtual: "%PYTHON%"
    set "CODIGO=1"
    goto :salir
)

echo [%date% %time%] ===== INICIO PROCESO DE INGESTA =====

call :inicio "1/8 convRecientes"
"%PYTHON%" convRecientes.py || goto :fallo

rem Después de la carga y antes del resto: lo reprocesado pasa por los pasos siguientes.
call :inicio "2/8 reprocesarErrores"
"%PYTHON%" reprocesarErrores.py --limite %LIMITE_REPROCESO% || goto :fallo

call :inicio "3/8 updateConvoca"
"%PYTHON%" updateConvoca.py || goto :fallo

call :inicio "4/8 resolverHistorial"
"%PYTHON%" resolverHistorial.py || goto :fallo

call :inicio "5/8 Docker ingesta de documentos"
docker info >nul 2>&1 || (
    echo [ERROR] Docker no responde: arranca Docker Desktop.
    goto :fallo
)
docker compose -f "%PROYECTO%docker-compose.yml" run --rm ingesta || goto :fallo

rem Después de la ingesta: comparte la GPU con ella y ya ha terminado.
call :inicio "6/8 clasificarBloques"
"%PYTHON%" clasificarBloques.py --pasada diaria --desde-id %BLOQUES_DESDE_ID% --limite %LIMITE_BLOQUES% || goto :fallo

rem Después de clasificarBloques: usa los bloques de los fragmentos. Primero completa
rem el objetivo de las ya resumidas cuyas bases han llegado; después título, resumen
rem y objetivo de las nuevas. Código 1 si OpenRouter rechaza la clave o no hay crédito.
call :inicio "7/8 resumirConvocatorias"
"%PYTHON%" resumirConvocatorias.py --desde %RESUMEN_DESDE% --limite %LIMITE_RESUMEN% || goto :fallo

call :inicio "8/8 estandarizarConvocatorias"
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
