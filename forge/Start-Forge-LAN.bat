@echo off
rem Like Start-Forge, but reachable from the other machines on your network, for when SpritesAPI runs on
rem a different laptop. No password: only on a network you trust. This machine's addresses are printed.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe ( echo Run Install-Forge.bat first. & pause & exit /b )
set HF_HUB_DISABLE_SYMLINKS_WARNING=1
if exist hf_token.txt set /p HF_TOKEN=<hf_token.txt
echo This machine's addresses (use one under Keys - Forge on the other laptop, with the port Forge prints):
ipconfig | findstr /i "IPv4"
.venv\Scripts\python.exe server.py --host 0.0.0.0 %*
pause
