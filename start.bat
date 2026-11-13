@echo off
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if errorlevel 1 (
  echo.
  echo PowerShell start failed. Trying cmd fallback…
  if not exist .venv (
    py -3 -m venv .venv 2>nul || python -m venv .venv
  )
  call .venv\Scripts\activate.bat
  python -m pip install -r requirements.txt
  if not exist .env if exist .env.example copy .env.example .env >nul
  python -m app serve --host 127.0.0.1 --port 8765
)
endlocal
