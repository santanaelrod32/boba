@echo off
setlocal
call "%~dp0Start.bat" check-now
set "STATUS=%ERRORLEVEL%"
pause
exit /b %STATUS%
