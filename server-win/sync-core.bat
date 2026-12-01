@echo off
cd /d "%~dp0"

rem Copy the shared core (..\chatroom) into .\core so this folder can be
rem shipped on its own. In dev you can skip it: app.py falls back to ..\chatroom.
rem Keep this file ASCII-only: cmd parses .bat with the OEM codepage, and
rem non-ASCII comments break on some locales.

if not exist "..\chatroom\server.py" (
  echo [FAIL] ..\chatroom\server.py not found. Run this inside the repo.
  exit /b 1
)

echo Syncing core from ..\chatroom to .\core ...
if not exist "core" mkdir "core"

robocopy "..\chatroom" "core" /E /XD ".venv" "__pycache__" "backups" ".git" ".pytest_cache" /XF "*.db" "*.db-wal" "*.db-shm" "config.json" "sessions_state.json" "*.log" "*.pyc" /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 (
  echo [FAIL] robocopy failed.
  exit /b 1
)

echo     done: %CD%\core
exit /b 0
