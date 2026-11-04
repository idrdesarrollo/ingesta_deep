@echo off
rem =============================================================================
rem  Proceso completo de ingesta, en orden:
rem    1. convRecientes.py           convocatorias recibidas entre ayer y hoy
rem    2. updateConvoca.py           recalcula estado de vigencia (Abierta/Pendiente/Cerrada)
rem    3. resolverHistorial.py       resuelve V9 (historial BDNS) pendiente
rem    4. docker: ingesta            documentos -> documento_chunks (ingest_documentos.py)
rem    5. estandarizarConvocatorias  fichas con LLM de las pendientes
rem
rem  Si un paso falla, se detiene y no ejecuta los siguientes (el 5 depende del 4).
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
rem Máximo de convocatorias enviadas al LLM en el paso 5 (cada una tiene coste).
set "LIMITE_ESTANDARIZACION=20"

cd /d "%PROYECTO%"
if not exist "%PYTHON%" (
    echo [ERROR] No existe el entorno virtual: "%PYTHON%"
    set "CODIGO=1"
    goto :salir
)

echo [%date% %time%] ===== INICIO PROCESO DE INGESTA =====

call :inicio "1/5 convRecientes"
"%PYTHON%" convRecientes.py || goto :fallo

call :inicio "2/5 updateConvoca"
"%PYTHON%" updateConvoca.py || goto :fallo

call :inicio "3/5 resolverHistorial"
"%PYTHON%" resolverHistorial.py || goto :fallo

call :inicio "4/5 Docker ingesta de documentos"
docker info >nul 2>&1 || (
    echo [ERROR] Docker no responde: arranca Docker Desktop.
    goto :fallo
)
docker compose -f "%PROYECTO%docker-compose.yml" run --rm ingesta || goto :fallo

call :inicio "5/5 estandarizarConvocatorias"
"%PYTHON%" estandarizarConvocatorias.py --pendientes || goto :fallo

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
