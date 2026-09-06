@echo off
rem Double-click this once. Makes a private Python environment beside this file and installs the model
rem libraries into it (several GB). Needs Python 3.10-3.12 and, for a GPU, an NVIDIA driver.
cd /d "%~dp0"
call :findpy
if "%PY%"=="" goto nopython
echo Making the environment ...
"%PY%" -m venv .venv || goto fail
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
echo Installing PyTorch with CUDA (a few GB) ...
python -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu124 || goto fail
echo Installing the rest ...
python -m pip install -r requirements.txt || goto fail
python -c "import torch; print('CUDA available:', torch.cuda.is_available()); print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'no GPU seen - Forge will run on the CPU, slowly')"
echo.
echo Done. Double-click Start-Forge.bat next. The first start downloads the models (about 10 GB), once.
pause
exit /b
:findpy
for %%P in (py.exe python3.exe python.exe) do (
  for /f "delims=" %%I in ('where %%P 2^>nul') do ( set "PY=%%I" & goto :eof )
)
goto :eof
:nopython
echo Python 3 is needed once: https://python.org/downloads  (tick "Add python.exe to PATH")
pause
exit /b
:fail
echo Something did not install. Copy the text above to Claude.
pause
