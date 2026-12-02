@echo off
setlocal
cd /d "%~dp0"

set "PYTHON_EXE="
if exist "runtime\python.exe" (
    set "PYTHON_EXE=runtime\python.exe"
    set "PYTHONNOUSERSITE=1"
    set "PYTHONDONTWRITEBYTECODE=1"
) else if exist ".venv\Scripts\python.exe" (
    set "PYTHON_EXE=.venv\Scripts\python.exe"
)

if "%PYTHON_EXE%"=="" (
    echo Neither portable runtime ^(runtime\python.exe^) nor .venv was found.
    pause
    exit /b 1
)

if exist "vendor\tesseract\tesseract.exe" (
    set "PATH=%~dp0vendor\tesseract;%PATH%"
)
if exist "tessdata" (
    set "TESSDATA_PREFIX=%~dp0tessdata"
)

echo Starting DocScan on http://127.0.0.1:8765 ...
if /I not "%~1"=="--no-browser" (
    start "" "http://127.0.0.1:8765"
)
"%PYTHON_EXE%" run.py
