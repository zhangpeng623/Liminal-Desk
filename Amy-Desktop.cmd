@echo off
setlocal
if not exist "%~dp0dist\Amy-S2\Amy.exe" (
  echo Missing Amy.exe. Run npm run pack in desktop first.
  pause
  exit /b 1
)
start "" "%~dp0dist\Amy-S2\Amy.exe" %*
