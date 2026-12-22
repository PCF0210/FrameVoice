@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "SHENGJI_DATA_DIR=%~dp0.userdata"
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" -m shengji.config --save-key
echo.
pause
