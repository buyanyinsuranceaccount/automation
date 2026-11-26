@echo off
cd /d "%~dp0backend"
set "PATH=%~dp0runtime\node;%~dp0runtime\python;%~dp0runtime\python\Scripts;%PATH%"
set "PLAYWRIGHT_BROWSERS_PATH=%~dp0runtime\ms-playwright"
set "DATA_DIR=%~dp0backend\data"
"%~dp0runtime\python\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 >> "%~dp0logs\backend.log" 2>&1
