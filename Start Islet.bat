@echo off
rem Starts WinIsland without a console window.
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
  echo First run: installing... & call "%~dp0Setup.bat"
)
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0island.py"
