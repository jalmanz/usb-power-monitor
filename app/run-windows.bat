@echo off
rem Double-click to start Sump Pump Monitor from source (after the one-time setup in README.md).
cd /d "%~dp0"
start "" ".venv\Scripts\pythonw.exe" -m sump_monitor %*
