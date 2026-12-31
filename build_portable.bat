@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Virtual environment missing. Running setup.bat first...
  call setup.bat
)

if not exist ".venv\Scripts\pyinstaller.exe" (
  echo [Sahara Mesh Ops] Installing PyInstaller into .venv...
  .venv\Scripts\python.exe -m pip install pyinstaller
  if errorlevel 1 (
    echo ERROR: Failed to install PyInstaller.
    pause
    exit /b 1
  )
)

echo [Sahara Mesh Ops] Building portable Windows bundle in dist\SaharaMeshOps\ ...
.venv\Scripts\pyinstaller.exe --noconfirm --clean sahara_mesh_ops.spec
if errorlevel 1 (
  echo ERROR: PyInstaller build failed.
  pause
  exit /b 1
)

echo.
echo [OK] Portable build complete!
echo   Copy the entire folder dist\SaharaMeshOps\ to any Windows laptop (no Python or .venv needed).
echo   Run dist\SaharaMeshOps\SaharaMeshOps.exe
pause
