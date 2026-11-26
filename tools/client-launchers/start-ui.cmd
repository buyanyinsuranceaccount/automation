@echo off
cd /d "%~dp0frontend"
set "PATH=%~dp0runtime\node;%~dp0runtime\python;%~dp0runtime\python\Scripts;%PATH%"
set "NEXT_DIST_DIR=.next-build"
"%~dp0runtime\node\node.exe" "%~dp0frontend\node_modules\next\dist\bin\next" start -H 127.0.0.1 -p 3000 >> "%~dp0logs\frontend.log" 2>&1
