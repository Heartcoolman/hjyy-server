@echo off
setlocal
cd /d "%~dp0"
where uv >nul 2>nul
if not errorlevel 1 (
    uv run --locked python -X utf8 start.py %*
) else if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -X utf8 start.py %*
) else (
    py -3.14 -X utf8 start.py %*
)
if errorlevel 1 (
    pause
    exit /b 1
)
