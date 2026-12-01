@echo off
rem Build the Windows distributable (folder + zip).
rem Keep this file ASCII-only: cmd parses .bat with the OEM codepage.
rem
rem Build in %TEMP% on purpose: PyInstaller wipes its own output folder on every
rem rebuild, and wiping a 155-file folder inside the repo trips the sandbox guard.
rem Only the final zip lands in dist\.
setlocal
cd /d "%~dp0"

set PY=C:\TSL\work_space\build\venv-win\Scripts\python.exe
if not exist "%PY%" (
  echo [FAIL] build venv missing: %PY%
  exit /b 1
)

set /p VER=<..\VERSION
set OUT=%TEMP%\agentroom-build-%RANDOM%

echo [1/4] Syncing core ...
call sync-core.bat
if errorlevel 1 exit /b 1

echo [2/4] PyInstaller (into %OUT%) ...
"%PY%" -m PyInstaller --noconfirm --clean --noconsole --name AgentRoom ^
  --paths "..\chatroom" --hidden-import server ^
  --distpath "%OUT%\dist" --workpath "%OUT%\work" --specpath "%OUT%" ^
  app.py
if errorlevel 1 exit /b 1

echo [3/4] Copying core next to the exe ...
xcopy "core" "%OUT%\dist\AgentRoom\core" /E /I /Q /Y >nul
if errorlevel 1 exit /b 1

echo [4/4] Zip ...
if not exist "dist" mkdir "dist"
if exist "dist\AgentRoom-%VER%-win64.zip" del /q "dist\AgentRoom-%VER%-win64.zip"
powershell -NoProfile -Command "Compress-Archive -Path '%OUT%\dist\AgentRoom\*' -DestinationPath 'dist\AgentRoom-%VER%-win64.zip' -CompressionLevel Optimal"
if errorlevel 1 exit /b 1

echo Done: %CD%\dist\AgentRoom-%VER%-win64.zip
