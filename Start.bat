@echo off
setlocal
set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%LocalAppData%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" goto missing_chrome

echo Opening Google Chrome for SofaScore...
start "" "%CHROME%" --remote-debugging-port=9222 --user-data-dir="C:\chrome_debug_profile" "https://www.sofascore.com"
if errorlevel 1 exit /b 1
timeout /t 5 /nobreak >nul
call "%~dp0start_bot.bat" "%~1"
exit /b %ERRORLEVEL%

:missing_chrome
echo Google Chrome was not found. Install it before running Start.bat.
exit /b 1
