#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "=================================================="
echo "   PRZYGOTOWANIE PACZKI OFFLINE (wheels/) - Linux"
echo "=================================================="
echo ""

PIP_PY="python3"
if [ -x "venv/bin/python" ]; then
    PIP_PY="./venv/bin/python"
fi

mkdir -p wheels
echo "Pobieranie pakietów z requirements.txt do katalogu wheels/ ..."
"$PIP_PY" -m pip download -r requirements.txt -d wheels "$@"

echo ""
echo "[OK] Paczka offline gotowa w katalogu wheels/ !"
echo "Skopiuj cały folder projektu (wraz z wheels/) na docelową maszynę Linux bez internetu"
echo "i uruchom ./install.sh (automatycznie wykryje tryb OFFLINE)."
