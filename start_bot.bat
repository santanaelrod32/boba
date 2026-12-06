@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "MODE=run"
if "%~1"=="" goto launch
if /i "%~1"=="pair" goto pair
echo Usage: start_bot.bat [pair]
exit /b 2

:pair
set "MODE=bot-setup"

:launch
set "PYTHON=python.exe"
if exist ".venv\Scripts\python.exe" set "PYTHON=.venv\Scripts\python.exe"
start "Tips Monitor" "%PYTHON%" -u monitor.py %MODE%
exit /b %ERRORLEVEL%
