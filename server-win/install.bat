@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ============================================
echo   Agent Room - Windows server setup
echo ============================================
echo.

rem Keep this file ASCII-only: cmd parses .bat with the OEM codepage.

rem ---------- 1. Python ----------
echo [1/5] Checking Python...
where python >nul 2>nul
if errorlevel 1 goto nopython
python -c "import sys;sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul
if errorlevel 1 goto oldpython
python -V
echo.

rem ---------- 2. core ----------
echo [2/5] Preparing core...
if exist "core\server.py" (
  echo     core\ already present, skip sync
) else (
  if exist "..\chatroom\server.py" (
    call sync-core.bat
    if errorlevel 1 goto corefail
  ) else (
    echo     [FAIL] no core. Put the chatroom folder next to this one,
    echo            or copy it here as .\core manually.
    goto corefail
  )
)
echo.

rem ---------- 3. venv ----------
echo [3/5] Creating virtual environment .venv ...
if exist ".venv\Scripts\python.exe" (
  echo     already exists, skip
) else (
  python -m venv .venv
  if errorlevel 1 goto venvfail
  echo     done
)
echo.

rem ---------- 4. deps ----------
echo [4/5] Installing dependencies (first run takes a while) ...
".venv\Scripts\python.exe" -m pip install --upgrade pip -q
".venv\Scripts\python.exe" -m pip install -r core\requirements.txt -q
if errorlevel 1 goto pipfail
rem pywebview is optional: without it the panel opens in the default browser
".venv\Scripts\python.exe" -m pip install -r core\requirements-desktop.txt -q
if errorlevel 1 echo     [warn] pywebview not installed, panel will use the browser.
echo.

rem ---------- 5. data folder + config ----------
echo [5/5] Preparing data folder ...
set "HOME_DIR=%LOCALAPPDATA%\AgentRoom"
if defined AGENTROOM_HOME set "HOME_DIR=%AGENTROOM_HOME%"
if not exist "%HOME_DIR%\work" mkdir "%HOME_DIR%\work"
set "CHATROOM_CONFIG=%HOME_DIR%\config.json"
set "CHATROOM_DB=%HOME_DIR%\chatroom.db"
set "CHATROOM_STATE=%HOME_DIR%\sessions_state.json"
if exist "%HOME_DIR%\config.json" (
  echo     config already exists: %HOME_DIR%\config.json
) else (
  ".venv\Scripts\python.exe" core\init_config.py --workdir "%HOME_DIR%\work"
  if errorlevel 1 goto cfgfail
)
echo.

echo ============================================
echo   Done
echo ============================================
echo.
echo   Data folder : %HOME_DIR%
echo   Console     : double-click AgentRoom.vbs   (no console window)
echo   With console: start.bat
echo   Self-check  : .venv\Scripts\python.exe core\doctor.py
echo   Auto start  : install-autostart.bat        (at logon, headless)
echo.
echo   For phone access use a tunnel, e.g. tailscale funnel --bg 8090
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

:corefail
echo.
echo [FAIL] core not found.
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
echo Try: .venv\Scripts\python.exe -m pip install -r core\requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
pause
exit /b 1

:cfgfail
echo.
echo [FAIL] config generation failed.
pause
exit /b 1
