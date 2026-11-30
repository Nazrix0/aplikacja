@echo off
setlocal
cd /d "%~dp0"

echo ==================================================
echo   PRZYGOTOWANIE PACZKI OFFLINE (wheels\) - Windows
echo ==================================================
echo.

set "PIP_PY=venv\Scripts\python.exe"
if not exist "%PIP_PY%" (
    py -3 --version >nul 2>&1
    if %errorlevel% equ 0 (
        set "PIP_PY=py -3"
    ) else (
        set "PIP_PY=python"
    )
)

if not exist "wheels" mkdir wheels
echo Pobieranie pakietow z requirements.txt do katalogu wheels\ ...
%PIP_PY% -m pip download -r requirements.txt -d wheels %*
if %errorlevel% neq 0 (
    echo [BLAD] Nie udalo sie pobrac pakietow offline. Sprawdz polaczenie z internetem.
    pause
    exit /b 1
)

echo.
echo [OK] Paczka offline gotowa w katalogu wheels\ !
echo Skopiuj caly folder projektu (wraz z wheels\) na docelowy komputer bez internetu
echo i uruchom install.bat (automatycznie wykryje tryb OFFLINE).
echo.
pause
