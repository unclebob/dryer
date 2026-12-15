@echo off
setlocal
set "ROOT=%~dp0"
set "PY=%ROOT%.venv\Scripts\python.exe"

if not exist "%PY%" (
    python -m venv "%ROOT%.venv"
    if errorlevel 1 exit /b 1
)

if not exist "%ROOT%.venv\Scripts\dryer.exe" (
    "%PY%" -m pip install -e "%ROOT%."
    if errorlevel 1 exit /b 1
)

"%PY%" -m dryer %*
exit /b %errorlevel%
