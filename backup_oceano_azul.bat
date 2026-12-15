@echo off
rem =============================================================================
rem  Backup de la base de Océano Azul con el pg_dump del contenedor docker
rem  "mi-postgres" (así no hace falta instalar PostgreSQL en Windows).
rem
rem  Credenciales: las de .env (DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD y,
rem  opcional, DB_SSLMODE), las mismas que usa el robot. La contraseña no se
rem  escribe en la línea de órdenes: pasa al contenedor como variable PGPASSWORD.
rem
rem  Formato custom de pg_dump (-Fc): comprimido; se restaura con pg_restore.
rem  Antes de copiarlo se comprueba que el archivo se puede leer (pg_restore -l).
rem  Salida: backups\<DB_NAME>_AAAAMMDD_HHMMSS.dump (carpeta ignorada por git).
rem
rem  Uso:  backup_oceano_azul.bat               (espera una tecla al terminar)
rem        backup_oceano_azul.bat --sin-pausa   (Programador de tareas)
rem
rem  Restaurar (ejemplo, SOBRESCRIBE la base de destino):
rem        docker cp backups\<archivo>.dump mi-postgres:/tmp/restaurar.dump
rem        docker exec -it mi-postgres pg_restore -h <host> -p <puerto> -U <usuario>
rem               -d <base> --clean --if-exists --no-owner /tmp/restaurar.dump
rem =============================================================================
setlocal
set "PAUSAR=1"
if /i "%~1"=="--sin-pausa" set "PAUSAR="
chcp 65001 >nul

set "PROYECTO=%~dp0"
set "CONTENEDOR=mi-postgres"
set "CODIGO=0"
cd /d "%PROYECTO%"

rem --- Credenciales de .env -------------------------------------------------
if not exist ".env" (
    echo [ERROR] No existe "%PROYECTO%.env" ^(ver .env.example^).
    set "CODIGO=1"
    goto :salir
)
set "DB_HOST=" & set "DB_PORT=" & set "DB_NAME=" & set "DB_USER=" & set "PGPASSWORD=" & set "PGSSLMODE="
for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
    if /i "%%A"=="DB_HOST"     set "DB_HOST=%%B"
    if /i "%%A"=="DB_PORT"     set "DB_PORT=%%B"
    if /i "%%A"=="DB_NAME"     set "DB_NAME=%%B"
    if /i "%%A"=="DB_USER"     set "DB_USER=%%B"
    if /i "%%A"=="DB_PASSWORD" set "PGPASSWORD=%%B"
    if /i "%%A"=="DB_SSLMODE"  set "PGSSLMODE=%%B"
)
if not defined DB_HOST set "DB_HOST=localhost"
if not defined DB_PORT set "DB_PORT=5432"
if not defined DB_USER set "DB_USER=postgres"
if not defined DB_NAME (
    echo [ERROR] Falta DB_NAME en .env.
    set "CODIGO=1"
    goto :salir
)

rem --- Contenedor -------------------------------------------------------------
set "CORRIENDO="
for /f "delims=" %%R in ('docker inspect -f "{{.State.Running}}" %CONTENEDOR% 2^>nul') do set "CORRIENDO=%%R"
if /i not "%CORRIENDO%"=="true" (
    echo [ERROR] El contenedor docker "%CONTENEDOR%" no existe o no está arrancado.
    echo         Arráncalo con: docker start %CONTENEDOR%
    set "CODIGO=1"
    goto :salir
)

rem --- Nombre del archivo -----------------------------------------------------
for /f %%F in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set "FECHA=%%F"
set "ARCHIVO=%DB_NAME%_%FECHA%.dump"
set "DESTINO=%PROYECTO%backups\%ARCHIVO%"
if not exist "%PROYECTO%backups" mkdir "%PROYECTO%backups"

rem --- Backup -----------------------------------------------------------------
echo [%date% %time%] pg_dump de %DB_NAME% en %DB_HOST%:%DB_PORT% (usuario %DB_USER%) ...
rem -w: sin pedir contraseña (falla si PGPASSWORD no vale). -e VAR sin valor:
rem docker la toma del entorno de esta ventana (no aparece en la línea de órdenes).
docker exec -e PGPASSWORD -e PGSSLMODE %CONTENEDOR% pg_dump -w -h "%DB_HOST%" -p "%DB_PORT%" -U "%DB_USER%" -d "%DB_NAME%" -Fc -f "/tmp/%ARCHIVO%"
if errorlevel 1 (
    echo [ERROR] pg_dump ha fallado: revisa las credenciales de .env y la conexión.
    set "CODIGO=1"
    goto :limpiar
)

echo [%date% %time%] Comprobando el archivo ...
docker exec %CONTENEDOR% pg_restore -l "/tmp/%ARCHIVO%" >nul
if errorlevel 1 (
    echo [ERROR] El archivo del backup no se puede leer con pg_restore.
    set "CODIGO=1"
    goto :limpiar
)

docker cp "%CONTENEDOR%:/tmp/%ARCHIVO%" "%DESTINO%" >nul
if errorlevel 1 (
    echo [ERROR] No se pudo copiar el backup del contenedor a "%DESTINO%".
    set "CODIGO=1"
    goto :limpiar
)
for %%F in ("%DESTINO%") do echo [OK] Backup: %%~fF ^(%%~zF bytes^)

:limpiar
docker exec %CONTENEDOR% rm -f "/tmp/%ARCHIVO%" >nul 2>&1

:salir
if "%CODIGO%"=="0" (echo [%date% %time%] ===== BACKUP TERMINADO =====) else (echo [%date% %time%] ===== BACKUP FALLIDO =====)
if defined PAUSAR pause
endlocal & exit /b %CODIGO%
