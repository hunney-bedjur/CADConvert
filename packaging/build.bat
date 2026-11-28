@echo off
rem Builds the CAD Convert installer. Runs packaging\build.ps1 without changing
rem the PowerShell execution policy. Options pass through, e.g. -SkipInstaller.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build.ps1" %*
set "RC=%ERRORLEVEL%"
echo.
pause
exit /b %RC%
