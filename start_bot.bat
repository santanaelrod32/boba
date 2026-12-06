@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "MODE=run"
if "%~1"=="" goto launch
if /i "%~1"=="pair" goto pair
if /i "%~1"=="check-now" goto one_shot
echo Usage: start_bot.bat [pair^|check-now]
exit /b 2

:one_shot
set "MODE=check-now"
goto launch

:pair
set "MODE=bot-setup"

:launch
set "PYTHON=python.exe"
if exist ".venv\Scripts\python.exe" set "PYTHON=.venv\Scripts\python.exe"
if "%MODE%"=="check-now" goto check_now
start "Tips Monitor" "%PYTHON%" -u monitor.py %MODE%
exit /b %ERRORLEVEL%

:check_now
"%PYTHON%" -u monitor.py check-now
exit /b %ERRORLEVEL%
