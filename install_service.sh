#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_NAME="tdc-server"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

EXTRA_ARGS=""
UNINSTALL=0

for arg in "$@"; do
    case "$arg" in
        --mock) EXTRA_ARGS="--mock" ;;
        --uninstall) UNINSTALL=1 ;;
    esac
done

if [ ! -d "/run/systemd/system" ] || ! command -v systemctl >/dev/null 2>&1; then
    echo "[BŁĄD] System nie korzysta z systemd." >&2
    exit 1
fi

if [ "$UNINSTALL" -eq 1 ]; then
    echo "Usuwanie usługi ${SERVICE_NAME}.service..."
    sudo systemctl stop "${SERVICE_NAME}" 2>/dev/null || true
    sudo systemctl disable "${SERVICE_NAME}" 2>/dev/null || true
    sudo rm -f "${SERVICE_FILE}"
    sudo systemctl daemon-reload
    echo "[OK] Usługa ${SERVICE_NAME}.service została usunięta."
    exit 0
fi

if [ ! -x "${SCRIPT_DIR}/venv/bin/python" ]; then
    echo "[BŁĄD] Brak ${SCRIPT_DIR}/venv/bin/python — uruchom najpierw ./install.sh" >&2
    exit 1
fi

RUN_USER="${SUDO_USER:-$USER}"
SERIAL_GROUP=""
if getent group dialout >/dev/null 2>&1; then
    SERIAL_GROUP="SupplementaryGroups=dialout"
elif getent group uucp >/dev/null 2>&1; then
    SERIAL_GROUP="SupplementaryGroups=uucp"
fi

echo "Instalowanie usługi systemd: ${SERVICE_FILE} (użytkownik: ${RUN_USER})..."
sudo tee "${SERVICE_FILE}" >/dev/null <<EOF
[Unit]
Description=TDC Hardware Control Server (PIK Time Systems TIA-V110)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
${SERIAL_GROUP}
WorkingDirectory=${SCRIPT_DIR}
ExecStart=${SCRIPT_DIR}/venv/bin/python ${SCRIPT_DIR}/server.py ${EXTRA_ARGS}
Restart=always
RestartSec=3
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now "${SERVICE_NAME}"

echo ""
echo "[OK] Usługa ${SERVICE_NAME}.service została zainstalowana i uruchomiona!"
echo "Przydatne komendy:"
echo "  sudo systemctl status ${SERVICE_NAME}"
echo "  sudo journalctl -u ${SERVICE_NAME} -f"
echo "  sudo systemctl restart ${SERVICE_NAME}"
echo "  ./install_service.sh --uninstall"
