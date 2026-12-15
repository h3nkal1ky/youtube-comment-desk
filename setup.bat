@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto install
where py >nul 2>nul
if errorlevel 1 goto python_fallback
py -3.15 -m venv .venv >nul 2>nul
if not errorlevel 1 goto install
py -3 -m venv .venv
if not errorlevel 1 goto install
:python_fallback
where python >nul 2>nul
if errorlevel 1 goto fail_python
python -m venv .venv
if errorlevel 1 goto fail_python
:install
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail_install
".venv\Scripts\python.exe" -m pip check
if errorlevel 1 goto fail_install
".venv\Scripts\python.exe" -c "from ytcomment.qt_gui import DeskWindow; print('Qt UI import OK')"
if errorlevel 1 goto fail_install
echo.
echo Installation complete.
pause
exit /b 0
:fail_python
echo Python 3 is missing or could not create .venv.
goto failed
:fail_install
echo Dependency installation or application import failed.
:failed
pause
exit /b 1
