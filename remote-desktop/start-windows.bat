@echo off
rem Starts the remote desktop on Windows. The first start installs what it needs.
chcp 65001 >nul
cd /d "%~dp0"
if exist .venv\Scripts\python.exe goto install
set PY=python
where py >nul 2>nul && set PY=py -3
%PY% -m venv .venv
if errorlevel 1 (
  echo Python is missing. Install it from https://www.python.org/downloads/ and start this again.
  pause
  exit /b 1
)
:install
.venv\Scripts\python.exe -m pip install --quiet --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  pause
  exit /b 1
)
.venv\Scripts\python.exe server.py %*
pause
