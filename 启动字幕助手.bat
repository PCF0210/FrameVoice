@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "FRAMEVOICE_DATA_DIR=%~dp0.userdata"

set "PYCON=python"
set "PYW=pythonw"
if exist ".venv\Scripts\python.exe" (
    set "PYCON=.venv\Scripts\python.exe"
    set "PYW=.venv\Scripts\pythonw.exe"
) else (
    where python >nul 2>nul
    if errorlevel 1 (
        echo 未找到 Python。请安装 Python 3.10 或更高版本，或使用打包后的免安装 EXE 版本。
        pause
        exit /b 1
    )
)

"%PYCON%" -c "import PySide6" >nul 2>nul
if errorlevel 1 (
    echo 首次运行：正在安装界面依赖，请稍候...
    "%PYCON%" -m pip install -r requirements.txt
    if errorlevel 1 goto fail
)

"%PYCON%" -c "from framevoice.core.media import resolve_tools; resolve_tools()" >nul 2>nul
if errorlevel 1 (
    echo 提示：尚未找到 FFmpeg / FFprobe。可以在启动后按界面提示安装并配置。
)

start "" "%PYW%" -m framevoice
exit /b 0

:fail
echo.
echo 依赖安装失败，请检查网络后重试，或手动运行：pip install -r requirements.txt
pause
exit /b 1
