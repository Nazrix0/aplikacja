"""Główny serwer sprzętowy TDC: właściciel portu szeregowego TIA-V110 + API + panel WWW."""

import argparse
import atexit
import logging
import os
import signal
import sys

from api.app import create_app
from core.config import ConfigManager
from core.controller import TDCController
from core.storage import MeasurementStorage


def parse_args():
    parser = argparse.ArgumentParser(
        description="Serwer sprzętowy TDC (TIA-V110): backend Serial + REST API + panel WWW offline."
    )
    parser.add_argument("--config", default="config.json", help="Ścieżka do pliku config.json")
    parser.add_argument("--host", default=None, help="Adres nasłuchiwania HTTP (nadpisuje config.json)")
    parser.add_argument("--port", type=int, default=None, help="Port HTTP (nadpisuje config.json)")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Uruchom z wbudowanym symulatorem TIA-V110 (do pracy i testów bez fizycznego sprzętu)",
    )
    parser.add_argument(
        "--no-autoconnect",
        action="store_true",
        help="Nie łącz automatycznie z portem szeregowym przy starcie serwera",
    )
    return parser.parse_args()


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = parse_args()

    config_manager = ConfigManager(args.config)
    cfg = config_manager.get()

    if args.mock or os.environ.get("TDC_DEVICE_MODE", "").lower() == "mock":
        config_manager.set_value("device", "mode", "mock", persist=False)
        cfg = config_manager.get()

    storage = MeasurementStorage(
        output_dir=cfg["storage"]["output_dir"],
        db_filename=cfg["storage"].get("db_filename", "baza_lokalna.db"),
        save_txt_files=bool(cfg["storage"].get("save_txt_files", True)),
    )
    controller = TDCController(
        config_manager=config_manager,
        storage=storage,
        auto_connect=not args.no_autoconnect,
    )

    atexit.register(controller.shutdown)

    def _handle_sigterm(signum, frame):
        controller.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _handle_sigterm)

    app = create_app(
        controller=controller,
        storage=storage,
        secret_key=cfg["api"].get("secret_key", "tdc-local-secret-change-me"),
    )

    host = args.host or cfg["api"]["host"]
    port = args.port or int(cfg["api"]["port"])
    debug = bool(cfg["api"].get("debug", False))

    print("===========================================================")
    print("        SERWER SPRZĘTOWY TDC (TIA-V110) - START            ")
    print("===========================================================")
    print(f"  Tryb urządzenia : {controller.device.mode_name.upper()}")
    print(f"  Port szeregowy  : {cfg['device']['port']} @ {cfg['device']['baudrate']} bps")
    print(f"  Aktywne kanały  : {cfg['measurement']['active_channels']} (z {cfg['measurement']['available_channels']})")
    print(f"  Panel WWW / API : http://{host}:{port}")
    print(f"  Katalog danych  : {os.path.abspath(cfg['storage']['output_dir'])}")
    print("===========================================================")

    try:
        app.run(host=host, port=port, debug=debug, use_reloader=False, threaded=True)
    finally:
        controller.shutdown()


if __name__ == "__main__":
    main()
