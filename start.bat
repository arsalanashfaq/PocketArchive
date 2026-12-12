@echo off
setlocal
cd /d "%~dp0"
echo Starting Pocket Archive...
echo Open http://127.0.0.1:8766
start "" http://127.0.0.1:8766
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 server.py
) else (
  python server.py
)
if errorlevel 1 (
  echo.
  echo Pocket Archive could not start. Install Python 3 from https://www.python.org/downloads/windows/ and make sure "Add python.exe to PATH" is selected.
  pause
)
