@echo off
REM One-click start for Windows: sets everything up the first time, then opens the dashboard.
cd /d "%~dp0"
title shop-stock-pilot

set "PY="
python --version >nul 2>&1 && set "PY=python"
if not defined PY ( py -3 --version >nul 2>&1 && set "PY=py -3" )
if not defined PY (
  echo Python 3.10 or newer is needed.
  echo Install it from https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^) and run this again.
  pause
  exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
  echo Your Python is too old. Please install Python 3.10 or newer from https://www.python.org/downloads/
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo First run: setting up ^(takes 1-3 minutes^)...
  %PY% -m venv .venv
  if errorlevel 1 ( echo Could not create the virtual environment. & pause & exit /b 1 )
)
".venv\Scripts\python.exe" -c "import shopstock, streamlit" >nul 2>&1
if errorlevel 1 (
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -e .
  if errorlevel 1 ( echo Install failed - see the messages above. & pause & exit /b 1 )
)
if not exist ".env" copy ".env.example" ".env" >nul

echo.
echo   shop-stock-pilot is starting -^> http://localhost:8501
echo   ^(first time? click "Load the demo store" or "Add my data"^)
echo   Close this window to stop.
echo.
".venv\Scripts\python.exe" -m shopstock.cli dashboard
pause
