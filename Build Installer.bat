@echo off
rem Rebuilds Islet.exe and Islet-Setup.exe into the "dist" folder.
cd /d "%~dp0"
".venv\Scripts\python.exe" build.py
pause
