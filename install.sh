#!/usr/bin/env bash
set -euo pipefail

# Przejdź zawsze do katalogu projektu
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

OFFLINE_MODE=0
AUTO_SERVICE=0
NO_PROMPT=0

for arg in "$@"; do
    case "$arg" in
        --offline) OFFLINE_MODE=1 ;;
        --service) AUTO_SERVICE=1 ;;
        --yes|-y) NO_PROMPT=1 ;;
    esac
done

echo "=================================================="
echo "    INSTALATOR ŚRODOWISKA - SYSTEM TDC (Linux)"
echo "=================================================="
echo ""

# Automatyczne wykrycie paczki offline (folder wheels/ z plikami .whl)
if [ -d "wheels" ] && ls wheels/*.whl >/dev/null 2>&1; then
    OFFLINE_MODE=1
fi

# 1. Sprawdzenie Pythona (>= 3.8) i modułu venv
echo "[1/6] Sprawdzanie Pythona 3 i modułu venv..."
if ! command -v python3 >/dev/null 2>&1; then
    if [ "$OFFLINE_MODE" -eq 1 ]; then
        echo "[BŁĄD] Brak python3 w systemie, a instalacja działa w trybie OFFLINE."
        exit 1
    fi
    echo "    Instalowanie python3..."
    if command -v apt-get >/dev/null 2>&1; then
        sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip
    elif command -v dnf >/dev/null 2>&1; then
        sudo dnf install -y python3 python3-pip
    elif command -v pacman >/dev/null 2>&1; then
        sudo pacman -Sy --noconfirm python python-pip
    else
        echo "[BŁĄD] Nieznany menedżer pakietów — zainstaluj python3 ręcznie."
        exit 1
    fi
fi

if ! python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)"; then
    echo "[BŁĄD] Wymagany jest Python 3.8 lub nowszy. Wykryto: $(python3 --version)"
    exit 1
fi
echo "    Wykryto: $(python3 --version)"

if ! python3 -m venv --help >/dev/null 2>&1 || ! python3 -c "import ensurepip" >/dev/null 2>&1; then
    if [ "$OFFLINE_MODE" -eq 1 ]; then
        echo "[BŁĄD] Brak modułu python3-venv / ensurepip, a instalacja działa w trybie OFFLINE."
        exit 1
    fi
    if command -v apt-get >/dev/null 2>&1; then
        PY_MINOR="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
        echo "    Instalowanie python3-venv (python${PY_MINOR}-venv)..."
        sudo apt-get update
        sudo apt-get install -y "python${PY_MINOR}-venv" || sudo apt-get install -y python3-venv
    fi
fi

# Opcjonalne pakiety systemowe dla wykresów lokalnych (wyniki.py) i bibliotek natywnych na Debian/Ubuntu
if [ "$OFFLINE_MODE" -eq 0 ]; then
    if command -v apt-get >/dev/null 2>&1; then
        MISSING_PKGS=""
        python3 -c "import tkinter" >/dev/null 2>&1 || MISSING_PKGS="$MISSING_PKGS python3-tk"
        if [ -n "$MISSING_PKGS" ]; then
            echo "    Doinstalowywanie opcjonalnych pakietów systemowych ($MISSING_PKGS)..."
            sudo apt-get update >/dev/null 2>&1 || true
            sudo apt-get install -y $MISSING_PKGS >/dev/null 2>&1 || \
                echo "    [UWAGA] Nie udało się zainstalować ($MISSING_PKGS) — serwer WWW i tryb PNG będą działać normalnie."
        fi
    elif command -v dnf >/dev/null 2>&1; then
        python3 -c "import tkinter" >/dev/null 2>&1 || \
            sudo dnf install -y python3-tkinter >/dev/null 2>&1 || true
    elif command -v pacman >/dev/null 2>&1; then
        python3 -c "import tkinter" >/dev/null 2>&1 || \
            sudo pacman -Sy --noconfirm tk >/dev/null 2>&1 || true
    fi
fi

# Ostrzeżenie o błędnym MPLBACKEND w środowisku powłoki (np. MPLBACKEND=ggplot)
if [ "${MPLBACKEND:-}" = "ggplot" ]; then
    echo "    [UWAGA] Wykryto nieprawidłową zmienną środowiskową MPLBACKEND=ggplot w Twojej powłoce."
    echo "            Na czas instalacji użyję MPLBACKEND=Agg. Usuń 'export MPLBACKEND=ggplot' z ~/.bashrc."
    export MPLBACKEND="Agg"
fi

# 2. Uprawnienia do portu szeregowego (dialout / uucp)
echo "[2/6] Konfiguracja uprawnień do portu szeregowego..."
SERIAL_GROUP=""
if getent group dialout >/dev/null 2>&1; then
    SERIAL_GROUP="dialout"
elif getent group uucp >/dev/null 2>&1; then
    SERIAL_GROUP="uucp"
fi

if [ -n "$SERIAL_GROUP" ]; then
    if ! id -nG "$USER" | grep -qw "$SERIAL_GROUP"; then
        echo "    Dodawanie użytkownika $USER do grupy $SERIAL_GROUP (wymagane sudo)..."
        sudo usermod -aG "$SERIAL_GROUP" "$USER"
        echo "    -> UWAGA: Po instalacji wyloguj się i zaloguj ponownie (lub uruchom usługę systemd), aby uprawnienia portu zadziałały."
    else
        echo "    Użytkownik $USER należy już do grupy $SERIAL_GROUP."
    fi
fi

# 3. Tworzenie lub naprawa venv
echo "[3/6] Przygotowanie wirtualnego środowiska (venv)..."
if [ ! -x "venv/bin/python" ] || [ ! -f "venv/bin/activate" ]; then
    if [ -d "venv" ]; then
        echo "    Wykryto niepełny katalog venv — tworzenie od nowa..."
        rm -rf venv
    fi
    python3 -m venv venv
    echo "    Venv utworzone pomyślnie."
else
    echo "    Venv już istnieje, pomijam tworzenie."
fi

# 4. Instalacja pakietów (online lub 100% offline z wheels/)
echo "[4/6] Instalacja zależności z requirements.txt..."
if [ ! -f "requirements.txt" ]; then
    echo "[BŁĄD] Brak pliku requirements.txt!"
    exit 1
fi

if [ "$OFFLINE_MODE" -eq 1 ]; then
    echo "    Tryb OFFLINE wykryty — instalacja z lokalnego folderu wheels/ ..."
    if ! ls wheels/*.whl >/dev/null 2>&1; then
        echo "[BŁĄD] Wybrano --offline, ale folder wheels/ nie zawiera plików .whl!"
        echo "Uruchom najpierw ./prepare_offline.sh na maszynie z internetem."
        exit 1
    fi
    ./venv/bin/python -m pip install --no-index --find-links=wheels -r requirements.txt
else
    echo "    Tryb ONLINE — aktualizacja pip i pobieranie pakietów..."
    ./venv/bin/python -m pip install --upgrade pip >/dev/null 2>&1 || true
    ./venv/bin/python -m pip install -r requirements.txt
fi

# Nadanie uprawnień wykonywania skryptom pomocniczym
chmod +x start.sh cli.sh install_service.sh prepare_offline.sh 2>/dev/null || true

# 5. Weryfikacja po instalacji (foldery userów, domyślny port Linux, pytest)
echo ""
echo "[5/6] Weryfikacja po instalacji (foldery, porty, pytest)..."
./venv/bin/python -m core.post_install

# 6. Automatyczne wykrywanie systemd i instalacja usługi w tle
echo ""
echo "[6/6] Wykrywanie menedżera usług (systemd)..."
if [ -d "/run/systemd/system" ] && command -v systemctl >/dev/null 2>&1; then
    echo "    Wykryto działający systemd."
    INSTALL_SVC=0
    if [ "$AUTO_SERVICE" -eq 1 ]; then
        INSTALL_SVC=1
    elif [ "$NO_PROMPT" -eq 0 ] && [ -t 0 ]; then
        read -r -p "    Czy zainstalować i uruchomić usługę tdc-server.service (autostart po restarcie)? [t/N]: " ans
        if [[ "$ans" =~ ^[tTyY]$ ]]; then
            INSTALL_SVC=1
        fi
    fi

    if [ "$INSTALL_SVC" -eq 1 ]; then
        ./install_service.sh
    else
        echo "    Pominięto instalację usługi. Możesz ją włączyć później: ./install_service.sh"
    fi
else
    echo "    System nie używa systemd — pomijam konfigurację usługi."
fi

echo ""
echo "=================================================="
echo "    INSTALACJA I WERYFIKACJA ZAKOŃCZONE SUKCESEM!"
echo "=================================================="
echo ""
echo "Uruchamianie bez ręcznego 'source venv/bin/activate':"
echo "  ./start.sh          - uruchom serwer (sprzęt Serial)"
echo "  ./start.sh --mock   - uruchom serwer w trybie symulatora"
echo "  ./cli.sh            - otwórz menu sterowania CLI"
echo ""
