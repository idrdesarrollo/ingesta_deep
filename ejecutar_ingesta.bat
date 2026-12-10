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
rem    9. sugerirProcedimiento.py    % de encaje de las no cerradas con los procedimientos de la
rem                                  plataforma IDR (Jev, OpenRouter; catálogo en solo lectura)
rem   10. estandarizarConvocatorias  fichas con LLM de las pendientes
rem
rem  Si un paso falla, se detiene y no ejecuta los siguientes (del 8 al 10 dependen del 6).
rem  Excepciones (avisan, código 0; lo pendiente se recoge al día siguiente):
rem  paso 7 con Ollama apagado, pasos 8 y 9 con OpenRouter sin responder y paso 9 con la
rem  base de la plataforma sin responder. Los pasos 2 y 3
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
rem Máximo de convocatorias enviadas al LLM en el paso 9 (cada una tiene coste).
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
rem Paso 9: máximo de convocatorias que envía a Jev por ejecución (nuevas primero, después
rem las que cambiaron o cuyo procedimiento cambió en la plataforma). ~0,0001 $ cada una:
rem 2000 cubren en un día la reclasificación de todas las no cerradas (~1.500) tras un
rem cambio del catálogo, por ~0,3 $ como mucho.
set "LIMITE_PROCEDIMIENTOS=2000"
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

call :inicio "1/10 convRecientes"
"%PYTHON%" convRecientes.py || goto :fallo

rem Después de la carga y antes del resto: lo reprocesado pasa por los pasos siguientes.
call :inicio "2/10 reprocesarErrores"
"%PYTHON%" reprocesarErrores.py --limite %LIMITE_REPROCESO% || goto :fallo

rem Antes de updateConvoca: lo que cambie en BDNS (fechas) entra en el recálculo de vigencia.
call :inicio "3/10 updateInfo"
"%PYTHON%" updateInfo.py --limite %LIMITE_REVISION% || goto :fallo

call :inicio "4/10 updateConvoca"
"%PYTHON%" updateConvoca.py || goto :fallo

call :inicio "5/10 resolverHistorial"
"%PYTHON%" resolverHistorial.py || goto :fallo

call :inicio "6/10 Docker ingesta de documentos"
docker info >nul 2>&1 || (
    echo [ERROR] Docker no responde: arranca Docker Desktop.
    goto :fallo
)
docker compose -f "%PROYECTO%docker-compose.yml" run --rm ingesta || goto :fallo

rem Después de la ingesta: comparte la GPU con ella y ya ha terminado.
call :inicio "7/10 clasificarBloques"
"%PYTHON%" clasificarBloques.py --pasada diaria --desde-id %BLOQUES_DESDE_ID% --limite %LIMITE_BLOQUES% || goto :fallo

rem Después de clasificarBloques: usa los bloques de los fragmentos. Primero rehace
rem título, resumen y objetivo de las que cambiaron sus datos clave; después completa
rem el objetivo de las ya resumidas cuyas bases han llegado, y al final las nuevas. Código 1 si OpenRouter rechaza la clave o no hay crédito.
call :inicio "8/10 resumirConvocatorias"
"%PYTHON%" resumirConvocatorias.py --desde %RESUMEN_DESDE% --limite %LIMITE_RESUMEN% || goto :fallo

rem Después del resumen: usa su título, resumen y objetivo. Código 0 con aviso si la
rem plataforma u OpenRouter no responden; 1 si OpenRouter rechaza la clave o no hay crédito.
rem Necesita PLATAFORMA_DB_* en .env (sin ellas, código 2: para el proceso).
call :inicio "9/10 sugerirProcedimiento"
"%PYTHON%" sugerirProcedimiento.py --limite %LIMITE_PROCEDIMIENTOS% || goto :fallo

call :inicio "10/10 estandarizarConvocatorias"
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
