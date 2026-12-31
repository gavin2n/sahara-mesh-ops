@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Virtual environment missing. Running setup.bat first...
  call setup.bat
)
echo [Sahara Mesh Ops] Starting DEMO SIMULATOR at http://127.0.0.1:8765 ...
start "" "http://127.0.0.1:8765"
.venv\Scripts\python.exe -m app.main --host 127.0.0.1 --port 8765 --demo
pause
