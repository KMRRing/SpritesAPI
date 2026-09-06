@echo off
rem Double-click this to run Forge. Leave the window open; SpritesAPI talks to it at http://127.0.0.1:5040
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Run Install-Forge.bat first.
  pause
  exit /b
)
set HF_HUB_DISABLE_SYMLINKS_WARNING=1
.venv\Scripts\python.exe server.py %*
pause
