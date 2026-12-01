@echo off
rem Remove the logon shortcut created by install-autostart.bat.
rem Keep this file ASCII-only.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$lnk=Join-Path ([Environment]::GetFolderPath('Startup')) 'Agent Room.lnk';" ^
  "if (Test-Path $lnk) { Remove-Item $lnk -Force; Write-Host '  removed' } else { Write-Host '  not installed' }"

echo.
pause
