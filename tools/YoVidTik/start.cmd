@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" -X utf8 -B "%~dp0app.py" --open-browser %*
) else if exist "%LOCALAPPDATA%\YoVidTik\venv\Scripts\python.exe" (
    "%LOCALAPPDATA%\YoVidTik\venv\Scripts\python.exe" -X utf8 -B "%~dp0app.py" --open-browser %*
) else (
    python -X utf8 -B "%~dp0app.py" --open-browser %*
)
if errorlevel 1 pause
