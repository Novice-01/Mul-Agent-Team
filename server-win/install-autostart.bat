@echo off
cd /d "%~dp0"

rem Put a shortcut in the Startup folder: at logon, run --headless
rem (server only, no window). Open the console manually with AgentRoom.vbs.
rem Keep this file ASCII-only.

if not exist ".venv\Scripts\python.exe" (
  echo .venv missing. Run install.bat first.
  pause
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$startup=[Environment]::GetFolderPath('Startup');" ^
  "$lnk=Join-Path $startup 'Agent Room.lnk';" ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($lnk);" ^
  "$s.TargetPath='%~dp0AgentRoom.vbs';" ^
  "$s.Arguments='--headless';" ^
  "$s.WorkingDirectory='%~dp0';" ^
  "$s.WindowStyle=7;" ^
  "$s.Description='Agent Room server (headless, starts at logon)';" ^
  "$s.Save();" ^
  "Write-Host ('  created: ' + $lnk)"

if errorlevel 1 (
  echo [FAIL] could not create the startup shortcut.
  pause
  exit /b 1
)

echo.
echo Done. The server will start headless at next logon.
echo To undo: uninstall-autostart.bat
echo.
pause
