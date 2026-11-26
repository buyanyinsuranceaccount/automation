@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "ROOT=%CD%"
set "PATH=%ROOT%\runtime\node;%ROOT%\runtime\python;%ROOT%\runtime\python\Scripts;%PATH%"
set "PLAYWRIGHT_BROWSERS_PATH=%ROOT%\runtime\ms-playwright"
set "DATA_DIR=%ROOT%\backend\data"
set "NEXT_DIST_DIR=.next-build"

if not exist "%ROOT%\logs" mkdir "%ROOT%\logs"
if not exist "%ROOT%\backend\data" mkdir "%ROOT%\backend\data"
if not exist "%ROOT%\backend\data\uploads" mkdir "%ROOT%\backend\data\uploads"
if not exist "%ROOT%\backend\data\browser" mkdir "%ROOT%\backend\data\browser"

echo.
echo  AI Insurance Portal - starting...
echo  UI:  http://localhost:3000
echo  API: http://localhost:8000/health
echo.

for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":8000" ^| findstr "LISTENING"') do taskkill /F /PID %%P >nul 2>&1
for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":3000" ^| findstr "LISTENING"') do taskkill /F /PID %%P >nul 2>&1

start "AI-Insurance-API" /MIN "%ROOT%\start-api.cmd"
timeout /t 3 /nobreak >nul
start "AI-Insurance-UI" /MIN "%ROOT%\start-ui.cmd"

echo Waiting for UI...
timeout /t 8 /nobreak >nul
start "" "http://localhost:3000"

echo.
echo Running.
echo Login credentials are in backend\.env
echo Stop with STOP.bat
echo.
pause
