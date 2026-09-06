@echo off
rem Double-click this once. Finds a Python that PyTorch supports (3.10-3.12), makes a private environment
rem beside this file, and installs the model libraries into it (several GB). Needs an NVIDIA driver for a GPU.
cd /d "%~dp0"
set "PY="
for %%V in (-3.12 -3.11 -3.10) do (
  if "%PY%"=="" ( py %%V -c "import sys" >nul 2>&1 && set "PY=py %%V" )
)
if "%PY%"=="" (
  for %%P in (python3.exe python.exe) do (
    if "%PY%"=="" ( for /f "delims=" %%I in ('where %%P 2^>nul') do ( if "%PY%"=="" set "PY=%%I" ) )
  )
)
if "%PY%"=="" goto nopython
echo Using: %PY%
%PY% doctor.py check
if errorlevel 2 goto stop
echo Making the environment ...
if not exist .venv\Scripts\python.exe ( %PY% -m venv .venv || goto fail )
.venv\Scripts\python.exe -m pip install --upgrade pip --disable-pip-version-check >nul 2>&1
.venv\Scripts\python.exe doctor.py install
if errorlevel 1 goto fail
pause
exit /b
:nopython
echo Python 3.12 is needed once: https://python.org/downloads
echo Tick "Add python.exe to PATH" and keep the "py launcher" ticked, then double-click this again.
pause
exit /b
:stop
echo.
pause
exit /b
:fail
echo.
echo Something did not install. Copy the text above to Claude.
pause
