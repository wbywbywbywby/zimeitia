@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" scripts\run_mock.py %*
) else (
    uv run --locked python scripts\run_mock.py %*
)
pause
