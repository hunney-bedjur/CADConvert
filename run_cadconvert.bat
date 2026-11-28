@echo off
rem CAD Convert - hunney_bedjur. Version: python run_cadconvert.py --version
rem Double-click: opens the CAD Convert window.
rem Command line:  run_cadconvert.bat --src "D:\in" --dst "D:\out" --from sldprt --to step
setlocal
title CAD Convert
set "HERE=%~dp0"

rem ---- checks run from this folder ----
rem "python -c" and "python -m" put the working folder first on sys.path. The
rem checks and pip therefore run here, never in the folder the command was
rem typed in, which may hold a supplier's files (CC-32).
pushd "%HERE%"
set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
  popd
  goto nopython
)
%PY% -c "import win32com.client" >nul 2>nul
if not errorlevel 1 goto checked
echo pywin32 is not installed. CAD Convert needs it to drive SOLIDWORKS.
choice /c YN /m "Install it now with pip"
if errorlevel 2 (
  popd
  goto end
)
%PY% -m pip install -r requirements.txt
%PY% -c "import win32com.client" >nul 2>nul
if errorlevel 1 (
  echo.
  echo pywin32 still cannot be imported. Close this window, open a new one and run again.
  popd
  goto end
)
:checked
popd

rem ---- run ----
rem From the folder the command was typed in, so a relative --src or --dst is
rem read against it (CC-29). Started as a script, so sys.path[0] is this
rem folder, not the working folder (CC-32).
if "%~1"=="" (
  %PY% "%HERE%run_cadconvert.py"
  if errorlevel 1 goto end
  exit /b 0
)
%PY% "%HERE%run_cadconvert.py" %*
goto end

:nopython
echo Python was not found.
echo Install Python 3 64-bit from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" during setup, then run this again.

:end
echo.
pause
