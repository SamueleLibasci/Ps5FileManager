@echo off
REM Avvia PS5 Space Explorer (richiede Python 3.9+ da python.org)
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -m ps5space %*
) else (
  where python >nul 2>nul
  if errorlevel 1 (
    echo.
    echo Python non trovato. Installalo da https://www.python.org/downloads/
    echo e durante l'installazione spunta "Add python.exe to PATH".
    echo.
    pause
    exit /b 1
  )
  python -m ps5space %*
)
if errorlevel 1 pause
