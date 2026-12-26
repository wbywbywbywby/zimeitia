@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0server\scripts\start_postgres.ps1" -OpenBrowser
if errorlevel 1 (
    pause
    exit /b 1
)
