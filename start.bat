@echo off
setlocal
cd /d "%~dp0"
set "studio=http://127.0.0.1:5173"

rem Reuse an already-running frontend even when its API is still starting.
curl.exe -fsS --max-time 3 "%studio%/src/main.js" >nul 2>nul
if not errorlevel 1 set "frontend_ok=1"

if not exist "web\node_modules\.bin\vite.cmd" (
    call npm --prefix web ci
    if errorlevel 1 goto failed
)

if not defined VITE_API_ORIGIN set "VITE_API_ORIGIN=http://127.0.0.1:8000"
set "api_ok="
curl.exe -fsS --max-time 3 "%VITE_API_ORIGIN%/health" 2>nul | findstr /L /C:"mock" >nul
if not errorlevel 1 (
    curl.exe -sS -o nul --max-time 3 -w "%%{http_code}" "%VITE_API_ORIGIN%/api/v1/projects" 2>nul | findstr /R /C:"^200$" /C:"^401$" >nul
    if not errorlevel 1 set "api_ok=1"
)

if defined api_ok goto api_ready
if not "%VITE_API_ORIGIN%"=="http://127.0.0.1:8000" goto failed
set "api_port=8000"
call :find_compatible_api
if defined api_ok goto api_ready
set "api_restarted=1"
set "api_port=8001"
call :find_api_port
if errorlevel 1 goto failed
set "VITE_API_ORIGIN=http://127.0.0.1:%api_port%"
if exist "server\.venv\Scripts\python.exe" (
    start "Pet Studio API" /D "%~dp0server" ".venv\Scripts\python.exe" scripts\run_mock.py --port %api_port%
) else (
    start "Pet Studio API" /D "%~dp0server" uv run --locked python scripts\run_mock.py --port %api_port%
)
curl.exe -fsS --retry 20 --retry-delay 1 --retry-connrefused --max-time 3 "%VITE_API_ORIGIN%/health" 2>nul | findstr /L /C:"mock" >nul
if errorlevel 1 goto failed

:api_ready
if defined frontend_ok if defined api_restarted goto frontend_restart_needed
if defined frontend_ok goto open

curl.exe -fsS --max-time 3 "%studio%/src/main.js" 2>nul | findstr /L /C:"App.vue" >nul
if not errorlevel 1 goto open
rem A stale Vite command lock can outlive the process. strictPort still prevents a second server.
call npm --prefix web run dev -- --open --bypass-lock
if errorlevel 1 goto failed
exit /b 0

:find_compatible_api
if %api_port% GTR 8009 exit /b 0
curl.exe -fsS --max-time 1 "http://127.0.0.1:%api_port%/health" 2>nul | findstr /L /C:"mock" >nul
if errorlevel 1 goto next_api_port
curl.exe -sS -o nul --max-time 1 -w "%%{http_code}" "http://127.0.0.1:%api_port%/api/v1/projects" 2>nul | findstr /R /C:"^200$" /C:"^401$" >nul
if errorlevel 1 goto next_api_port
set "api_ok=1"
set "VITE_API_ORIGIN=http://127.0.0.1:%api_port%"
exit /b 0

:next_api_port
set /a api_port+=1
goto find_compatible_api

:open
start "" "%studio%/"
exit /b 0

:failed
echo Startup failed. Check the API address and ports 8000-8009 and 5173.
pause
exit /b 1

:frontend_restart_needed
echo The API was updated, but the existing Vite window still uses the old API port.
echo Stop the existing Vite window, then run start.bat again.
pause
exit /b 1

:find_api_port
if %api_port% GTR 8009 exit /b 1
curl.exe -fsS --max-time 1 "http://127.0.0.1:%api_port%/health" >nul 2>nul
if not errorlevel 1 (
    set /a api_port+=1
    goto find_api_port
)
exit /b 0
