@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist config.json (
  echo config.json missing. Run install.bat first.
  pause
  exit /b 1
)

set PY=python
if exist ".venv\Scripts\python.exe" set PY=.venv\Scripts\python.exe

set PORT=8090
for /f "delims=" %%p in ('"%PY%" -c "import json;print(json.load(open('config.json'))['port'])"') do set PORT=%%p

echo.
echo   Agent Room  http://127.0.0.1:%PORT%/
echo   控制台面板  http://127.0.0.1:%PORT%/panel   (或双击 start_panel.bat 开原生窗口)
echo   Ctrl+C to stop
echo.
"%PY%" -m uvicorn server:app --host 0.0.0.0 --port %PORT%
pause
