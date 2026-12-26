@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -u desk\pc_agent.py %*
pause
