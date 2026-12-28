@echo off
cd /d "%~dp0"
echo Close Desk on your CAM before updating. A backup will be created.
powershell.exe -NoProfile -File "%~dp0desk\update.ps1" %*
if errorlevel 1 (
    echo Update failed. Check that the paired CAM is online and Desk is closed.
) else (
    echo Update complete. Open Liminal Desk on CAM, then run Liminal-Desk-Agent.cmd.
)
pause
