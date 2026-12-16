@echo off
REM Avvia PS5 Space Explorer (richiede Python 3.10+ da python.org)
cd /d "%~dp0"
python -m ps5space %*
if errorlevel 1 pause
