@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist FastLogOSS.exe (
  echo Missing WinSW wrapper. See docs\INSTALL.md. 1>&2
  exit /b 1
)
if /i "%~1"=="install" goto run
if /i "%~1"=="start" goto run
if /i "%~1"=="status" goto run
if /i "%~1"=="stop" goto run
if /i "%~1"=="uninstall" goto run
echo Usage: service.bat install ^| start ^| status ^| stop ^| uninstall 1>&2
exit /b 2

:run
"%~dp0FastLogOSS.exe" %~1
exit /b %ERRORLEVEL%
