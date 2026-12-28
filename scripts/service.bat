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
if /i "%~1"=="stop" goto stop
if /i "%~1"=="uninstall" goto uninstall
echo Usage: service.bat install ^| start ^| status ^| stop ^| uninstall 1>&2
exit /b 2

:run
"%~dp0FastLogOSS.exe" %~1
exit /b %ERRORLEVEL%

:stop
"%~dp0FastLogOSS.exe" stop
if errorlevel 1 exit /b %ERRORLEVEL%
powershell.exe -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $id=([xml](Get-Content -Raw -LiteralPath '.\FastLogOSS.xml')).service.id; $svc=Get-Service -Name $id; $svc.WaitForStatus('Stopped',[TimeSpan]::FromMinutes(12))"
exit /b %ERRORLEVEL%

:uninstall
powershell.exe -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $id=([xml](Get-Content -Raw -LiteralPath '.\FastLogOSS.xml')).service.id; if ((Get-Service -Name $id).Status -ne 'Stopped') { throw 'Wait for service.bat stop to complete before uninstalling.' }"
if errorlevel 1 exit /b %ERRORLEVEL%
goto run
