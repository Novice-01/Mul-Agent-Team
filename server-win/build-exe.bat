@echo off
setlocal
cd /d "%~dp0"

echo ============================================
echo   Agent Room - build single-folder exe
echo ============================================
echo.
echo Optional. The folder + AgentRoom.vbs already works without building.
echo Build it when you want a real .exe to pin to the taskbar.
echo.
echo Keep this file ASCII-only.

if not exist ".venv\Scripts\python.exe" (
  echo [FAIL] .venv missing. Run install.bat first.
  pause
  exit /b 1
)

echo [1/3] Syncing core ...
call sync-core.bat
if errorlevel 1 goto fail
echo.

echo [2/3] Installing PyInstaller ...
".venv\Scripts\python.exe" -m pip install pyinstaller -q
if errorlevel 1 goto fail
echo.

echo [3/3] Building ...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --windowed --name AgentRoom --add-data "core;core" app.py
if errorlevel 1 goto fail
echo.

echo ============================================
echo   Done
echo ============================================
echo.
echo   dist\AgentRoom\AgentRoom.exe
echo.
echo   The exe carries code only. Config and data still live in
echo   %%LOCALAPPDATA%%\AgentRoom, so upgrading = replace the folder.
echo.
pause
exit /b 0

:fail
echo.
echo [FAIL] build failed, see the log above.
pause
exit /b 1
