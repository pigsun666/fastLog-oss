@echo off
setlocal
set "PYTHONUTF8=1"
cd /d "%~dp0.." || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  echo Missing .venv\Scripts\python.exe. See docs\INSTALL.md. 1>&2
  exit /b 1
)
set "PYTHONDONTWRITEBYTECODE=1"
".venv\Scripts\python.exe" -B "scripts\check_python.py"
if errorlevel 1 exit /b 1
if /i "%~1"=="--version" goto version
echo FastLog OSS will run in this window. Press Ctrl+C to stop it.
".venv\Scripts\python.exe" -m fastlog serve
exit /b %ERRORLEVEL%

:version
".venv\Scripts\python.exe" -m fastlog --version
exit /b %ERRORLEVEL%
