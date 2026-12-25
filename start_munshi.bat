@echo off
setlocal
set "MUNSHI_NO_ELEVATION="
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_munshi.ps1"
endlocal
