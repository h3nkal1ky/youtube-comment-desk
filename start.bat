@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo First run setup.bat
    pause
    exit /b 1
)
if /I "%~1"=="debug" (
    ".venv\Scripts\python.exe" -m ytcomment.qt_gui
    pause
) else (
    start "" ".venv\Scripts\pythonw.exe" -m ytcomment.qt_gui
)
