@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================
echo   Agent Room - server setup
echo ============================================
echo.

echo [1/4] Checking Python...
where python >nul 2>nul
if errorlevel 1 goto nopython
python -c "import sys;sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul
if errorlevel 1 goto oldpython
python -V
echo.

echo [2/4] Creating virtual environment .venv ...
if exist ".venv\Scripts\python.exe" (
  echo     already exists, skip
) else (
  python -m venv .venv
  if errorlevel 1 goto venvfail
  echo     done
)
echo.

echo [3/4] Installing dependencies (first run takes a while) ...
".venv\Scripts\python.exe" -m pip install --upgrade pip -q
".venv\Scripts\python.exe" -m pip install -r requirements.txt -q
if errorlevel 1 goto pipfail
echo     done
echo.

echo [4/4] Generating config.json ...
if exist config.json (
  echo     already exists, skip
) else (
  ".venv\Scripts\python.exe" init_config.py
  if errorlevel 1 goto cfgfail
)
echo.

echo ============================================
echo   Done
echo ============================================
echo.
echo Next:
echo   1) double-click start_panel.bat for the desktop console (or start.bat for headless)
echo   2) run doctor.py to self-check
echo   3) for phone access use a tunnel, e.g. tailscale funnel --bg 8090
echo.
pause
exit /b 0

:nopython
echo.
echo [FAIL] python not found.
echo Install Python 3.10+ and tick "Add python.exe to PATH".
echo https://www.python.org/downloads/
pause
exit /b 1

:oldpython
echo.
echo [FAIL] Python too old, 3.10+ required.
python -V
pause
exit /b 1

:venvfail
echo.
echo [FAIL] cannot create venv. Check disk space and permissions.
pause
exit /b 1

:pipfail
echo.
echo [FAIL] pip install failed. Usually network or proxy.
echo Try: .venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
pause
exit /b 1

:cfgfail
echo.
echo [FAIL] config generation failed.
pause
exit /b 1
