@echo off
rem Starts Outlet Insights. The first run creates a private Python environment and takes a few minutes.
setlocal
cd /d "%~dp0"

".venv\Scripts\python.exe" -c "" >nul 2>&1
if not errorlevel 1 goto install

set "PYTHON=py -3"
%PYTHON% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto create
set "PYTHON=python"
%PYTHON% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto create
echo Python 3.10 or newer was not found.
echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
echo Then double-click this file again.
pause
exit /b 1

:create
echo Setting up for the first time. This takes a few minutes...
if exist ".venv" rmdir /s /q ".venv"
%PYTHON% -m venv .venv
if errorlevel 1 goto failed

:install
fc /b requirements.txt ".venv\installed-requirements.txt" >nul 2>&1
if not errorlevel 1 goto start
echo Installing the required packages...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet -r requirements.txt
if errorlevel 1 goto failed
copy /y requirements.txt ".venv\installed-requirements.txt" >nul

:start
echo Opening Outlet Insights in your browser. Keep this window open. Close it to stop the app.
".venv\Scripts\python.exe" -m streamlit run app.py
pause
exit /b 0

:failed
echo Setup did not finish. Check your internet connection and double-click this file again.
pause
exit /b 1
