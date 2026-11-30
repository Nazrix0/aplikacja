@echo off
cd /d "%~dp0"
if not exist "venv\Scripts\python.exe" (
    echo [BLAD] Brak srodowiska venv. Uruchom najpierw install.bat
    exit /b 1
)
"venv\Scripts\python.exe" server.py %*
