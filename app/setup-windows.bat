@echo off
rem One-time setup for Sump Pump Monitor on Windows. Double-click this file.
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Python is not installed.
  echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH",
  echo then double-click this file again.
  pause
  exit /b 1
)
echo Setting up Sump Pump Monitor. This takes a few minutes...
py -3 -m venv .venv
if errorlevel 1 goto failed
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\python -m pip install -r requirements.txt
if errorlevel 1 goto failed
echo.
echo Setup complete. Double-click run-windows.bat to start Sump Pump Monitor.
pause
exit /b 0
:failed
echo.
echo Setup failed. Check your internet connection and try again.
pause
exit /b 1
