@echo off
echo Stopping AI Insurance Portal...
for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":8000" ^| findstr "LISTENING"') do taskkill /F /PID %%P >nul 2>&1
for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":3000" ^| findstr "LISTENING"') do taskkill /F /PID %%P >nul 2>&1
taskkill /FI "WINDOWTITLE eq AI-Insurance-API*" /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq AI-Insurance-UI*" /F >nul 2>&1
echo Stopped.
pause
