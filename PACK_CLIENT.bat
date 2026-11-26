@echo off
cd /d "%~dp0"
echo Building self-contained client zip...
echo This can take several minutes on first run.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\pack-client.ps1"
echo.
pause
