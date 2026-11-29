@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" -X utf8 -B "%~dp0app.py" %*
) else if exist "%LOCALAPPDATA%\Cutroom\venv\Scripts\python.exe" (
    "%LOCALAPPDATA%\Cutroom\venv\Scripts\python.exe" -X utf8 -B "%~dp0app.py" %*
) else (
    python -X utf8 -B "%~dp0app.py" %*
)
if errorlevel 1 pause
