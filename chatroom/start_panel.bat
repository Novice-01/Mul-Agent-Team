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

rem 桌面窗口依赖是可选的：装不上就用浏览器打开，功能一样
"%PY%" -c "import webview" >nul 2>nul
if errorlevel 1 (
  echo 首次运行，正在安装桌面窗口依赖 pywebview ...
  "%PY%" -m pip install -r requirements-desktop.txt -q
  if errorlevel 1 (
    echo   安装失败，将改用浏览器打开面板。
  )
)

"%PY%" desktop.py %*
if errorlevel 1 pause
