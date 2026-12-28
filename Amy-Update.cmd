@echo off
setlocal
cd /d "%~dp0"
echo Exit Amy on the CAM and stop the MaixVision run before updating.
echo This backs up and updates the installed app and its MaixVision copy, if present.
powershell.exe -NoProfile -File "%~dp0desk\update.ps1" -IncludeMaixVision %*
if errorlevel 1 (
    echo Update failed. Check the messages above before retrying.
    pause
    exit /b 1
)
echo Update complete. Open Liminal Desk on the CAM, then run Amy-Desktop.cmd.
pause
