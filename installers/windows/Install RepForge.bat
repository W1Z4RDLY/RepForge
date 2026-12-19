@echo off
rem RepForge installer for Windows: double-click this file.
set "PS1=%~dp0install.ps1"
if not exist "%PS1%" set "PS1=%~dp0installers\windows\install.ps1"
if not exist "%PS1%" (
  echo Please unzip the whole RepForge folder first ^(right-click the zip, Extract All^),
  echo then double-click "Install RepForge.bat" inside the unzipped folder.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%PS1%"
echo.
pause
