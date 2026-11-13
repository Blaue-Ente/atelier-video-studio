@echo off
setlocal
cd /d "%~dp0"

echo Checking Python 3.12 (Kokoro TTS does not install on 3.13+)...
py -3.12 -c "import sys; print(sys.version)" 2>nul
if errorlevel 1 (
  py -3.11 -c "import sys; print(sys.version)" 2>nul
  if errorlevel 1 (
    py -3.10 -c "import sys; print(sys.version)" 2>nul
    if errorlevel 1 (
      echo.
      echo Python 3.12 is required ^(3.10 or 3.11 also work^). Do not use 3.13+.
      echo Install from https://www.python.org/downloads/
      echo.
    )
  )
)

where espeak-ng >nul 2>nul
if errorlevel 1 (
  if not exist "%ProgramFiles%\eSpeak NG\espeak-ng.exe" (
    if not exist "%ProgramFiles(x86)%\eSpeak NG\espeak-ng.exe" (
      echo WARNING: espeak-ng was not found. Kokoro needs eSpeak NG:
      echo   https://github.com/espeak-ng/espeak-ng/releases
      echo   or: choco install espeak
      echo.
    )
  )
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if errorlevel 1 (
  echo.
  echo PowerShell start failed. Trying cmd fallback with Python 3.12…
  py -3.12 -c "import sys" 2>nul
  if errorlevel 1 (
    echo Python 3.12 not found. Aborting. Kokoro does not install on 3.13+.
    exit /b 1
  )
  if not exist .venv (
    py -3.12 -m venv .venv
  )
  call .venv\Scripts\activate.bat
  python -m pip install -r requirements.txt
  if not exist .env if exist .env.example copy .env.example .env >nul
  python -m app serve --host 127.0.0.1 --port 8765
)
endlocal
