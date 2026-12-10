@echo off
rem Creates the Python environment WinIsland needs (run once).
cd /d "%~dp0"
python -m venv .venv
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
echo Done. Double-click "Start Islet.bat" to run.
