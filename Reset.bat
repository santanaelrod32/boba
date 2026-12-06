@echo off
cd /d "%~dp0" || exit /b 1
python monitor.py reset-unresolved
pause
