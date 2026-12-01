@echo off
rem Rebuild the embedded Tailscale client AAR (Windows).
rem Requires Go, gomobile, Android SDK + NDK on PATH, and `gomobile init` done.
setlocal
cd /d "%~dp0"
if not exist "..\app\libs" mkdir "..\app\libs"

gomobile bind -v -target=android -androidapi 24 -javapkg com.agentroom.app.ts -o "..\app\libs\tsnetbridge.aar" .
if errorlevel 1 exit /b 1

dir "..\app\libs\tsnetbridge.aar"
