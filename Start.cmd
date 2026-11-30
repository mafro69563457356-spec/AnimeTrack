@echo off
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Install Python 3.10+ from python.org first, then reopen Start.cmd.
  pause
  exit /b 1
)
set "HOST=127.0.0.1"
set "PORT=8765"
set "ANIMETRACK_SECURE_COOKIE=0"
set /p "ANIMETRACK_INVITE=Choose a private registration code (empty = no registrations): "
start "" http://127.0.0.1:8765
py -3 server.py
pause
