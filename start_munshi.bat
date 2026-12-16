@echo off
setlocal
set MUNSHI_NO_ELEVATION=1
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_munshi.ps1"
endlocal
