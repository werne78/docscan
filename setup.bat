@echo off
setlocal
cd /d "%~dp0"

echo ============================================================
echo   DocScan Portable Setup
echo ============================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup.ps1" %*
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo Setup failed with exit code %EXIT_CODE%.
    if /I not "%DOCSCAN_NO_PAUSE%"=="1" pause
    exit /b %EXIT_CODE%
)

echo Setup finished successfully! Run start.bat to launch DocScan.
if /I not "%DOCSCAN_NO_PAUSE%"=="1" pause
exit /b 0
