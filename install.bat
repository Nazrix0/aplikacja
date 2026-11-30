@echo off
setlocal EnableDelayedExpansion
:: Gwarantuje wykonanie w folderze projektu
cd /d "%~dp0"

set "OFFLINE_MODE=0"
set "INSTALL_TASK=0"
set "NO_PAUSE=0"

for %%A in (%*) do (
    if /I "%%~A"=="--offline" set "OFFLINE_MODE=1"
    if /I "%%~A"=="--autostart" set "INSTALL_TASK=1"
    if /I "%%~A"=="--no-pause" set "NO_PAUSE=1"
)

echo ==================================================
echo     INSTALATOR SRODOWISKA - SYSTEM TDC (Windows)
echo ==================================================
echo.

:: 1. Wykrywanie Pythona (py -3 lub python) oraz sprawdzenie wersji >= 3.8
echo [1/5] Sprawdzanie instalacji Pythona...
set "PY_CMD="

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>&1
if %errorlevel% equ 0 (
    set "PY_CMD=py -3"
) else (
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>&1
    if !errorlevel! equ 0 (
        set "PY_CMD=python"
    )
)

if "%PY_CMD%"=="" (
    echo [BLAD] Nie znaleziono Pythona w wersji 3.8 lub nowszej!
    echo Pobierz Pythona z python.org i zaznacz opcje "Add Python to PATH".
    goto :fail
)

for /f "delims=" %%V in ('%PY_CMD% --version 2^>^&1') do echo     Wykryto: %%V (%PY_CMD%)

:: 2. Tworzenie lub naprawa venv
echo [2/5] Przygotowanie wirtualnego srodowiska (venv)...
if not exist "venv\Scripts\python.exe" (
    if exist "venv" (
        echo     Wykryto niepelny katalog venv — tworzenie od nowa...
        rmdir /s /q "venv"
    )
    %PY_CMD% -m venv venv
    if !errorlevel! neq 0 (
        echo [BLAD] Nie udalo sie utworzyc srodowiska venv.
        goto :fail
    )
    echo     Venv utworzone pomyslnie.
) else (
    echo     Venv juz istnieje, pomijam tworzenie.
)

:: 3. Wykrywanie trybu offline (katalog wheels\)
if exist "wheels\*.whl" (
    set "OFFLINE_MODE=1"
)

echo [3/5] Instalacja zaleznosci z requirements.txt...
if not exist "requirements.txt" (
    echo [BLAD] Brak pliku requirements.txt w glownym folderze!
    goto :fail
)

if "%OFFLINE_MODE%"=="1" (
    echo     Tryb OFFLINE wykryty — instalacja z lokalnego folderu wheels\ ...
    if not exist "wheels\*.whl" (
        echo [BLAD] Wybrano --offline, ale folder wheels\ jest pusty lub nie istnieje!
        echo Uruchom najpierw prepare_offline.bat na komputerze z internetem.
        goto :fail
    )
    venv\Scripts\python.exe -m pip install --no-index --find-links=wheels -r requirements.txt
) else (
    echo     Tryb ONLINE — aktualizacja pip i pobieranie pakietow...
    venv\Scripts\python.exe -m pip install --upgrade pip >nul 2>&1
    venv\Scripts\python.exe -m pip install -r requirements.txt
)

if %errorlevel% neq 0 (
    echo [BLAD] Instalacja pakietow zakonczyla sie bledem.
    echo Jesli nie masz dostepu do internetu, skopiuj folder wheels\ i uruchom ponownie.
    goto :fail
)

:: 4. Weryfikacja po instalacji (foldery userow, porty, testy pytest)
echo.
echo [4/5] Weryfikacja po instalacji (foldery, konfiguracja, pytest)...
venv\Scripts\python.exe -m core.post_install
if %errorlevel% neq 0 (
    echo [BLAD] Weryfikacja po instalacji wykazala bledy!
    goto :fail
)

:: 5. Wykrywanie harmonogramu zadan Windows (opcjonalny autostart)
echo.
echo [5/5] Sprawdzanie mozliwosci autostartu (Harmonogram Zadan Windows)...
where schtasks >nul 2>&1
if %errorlevel% equ 0 (
    if "%INSTALL_TASK%"=="0" if "%NO_PAUSE%"=="0" (
        set /p "ASK_TASK=Czy skonfigurowac automatyczny start server.py po zalogowaniu? [t/N]: "
        if /I "!ASK_TASK!"=="t" set "INSTALL_TASK=1"
        if /I "!ASK_TASK!"=="y" set "INSTALL_TASK=1"
    )
    if "!INSTALL_TASK!"=="1" (
        schtasks /Create /TN "TDC_Server_TIA_V110" /TR "\"%~dp0start.bat\"" /SC ONLOGON /F >nul 2>&1
        if !errorlevel! equ 0 (
            echo     [OK] Dodano zadanie autostartu "TDC_Server_TIA_V110".
        ) else (
            echo     [UWAGA] Nie udalo sie dodac zadania autostartu (moze wymagac uprawnien Administratora).
        )
    ) else (
        echo     Pominieto konfiguracje autostartu.
    )
)

echo.
echo ==================================================
echo     INSTALACJA I WERYFIKACJA ZAKONCZONE SUKCESEM!
echo ==================================================
echo.
echo Uruchamianie bez recznego "activate":
echo   start.bat          - uruchom serwer (sprzet Serial)
echo   start.bat --mock   - uruchom serwer w trybie symulatora
echo   cli.bat            - otworz menu sterowania CLI
echo.
if "%NO_PAUSE%"=="0" pause
exit /b 0

:fail
echo.
if "%NO_PAUSE%"=="0" pause
exit /b 1
