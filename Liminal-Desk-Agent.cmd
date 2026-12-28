@echo off
cd /d "%~dp0"
if exist "dist\Liminal-Desk-Agent.exe" (
    start "" "dist\Liminal-Desk-Agent.exe" %*
) else (
    start "" ".venv\Scripts\pythonw.exe" desk\pc_agent.py %*
)
