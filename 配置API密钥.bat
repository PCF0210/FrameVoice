@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "FRAMEVOICE_DATA_DIR=%~dp0.userdata"
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" -m framevoice.common.config --save-key
echo.
pause
