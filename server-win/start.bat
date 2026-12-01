@echo off
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo .venv missing. Run install.bat first.
  pause
  exit /b 1
)

echo.
echo   Agent Room - Windows server
echo   Data folder: %LOCALAPPDATA%\AgentRoom
echo   Ctrl+C to stop
echo.

".venv\Scripts\python.exe" app.py %*
if errorlevel 1 pause
