@echo off
setlocal
cd /d "%~dp0"
echo [Sahara Mesh Ops] Setting up Python virtual environment...

where py >nul 2>&1
if %errorlevel%==0 (
  set PY=py -3
) else (
  set PY=python
)

%PY% -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] < (3, 15) else 1)"
if errorlevel 1 (
  echo ERROR: Python 3.11 to 3.14 is required. Install Python 3.12 from python.org and check "Add Python to PATH".
  pause
  exit /b 1
)

%PY% -m venv .venv
if errorlevel 1 (
  echo ERROR: Could not create the virtual environment. Install Python 3.12 from python.org and check "Add Python to PATH".
  pause
  exit /b 1
)

call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
if errorlevel 1 (
  echo ERROR: Failed to install dependencies. Check internet connection before departing.
  pause
  exit /b 1
)

echo.
echo [OK] Setup complete!
echo   - Real radios:  double-click start.bat
echo   - Demo mode:    double-click start_demo.bat
pause
