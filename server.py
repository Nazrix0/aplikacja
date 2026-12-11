"""Główny serwer sprzętowy TDC: właściciel portu szeregowego TIA-V110 + API (TLS 1.3) + panel WWW."""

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
from core.tls import build_tls13_server_context, ensure_tls_certificate, resolve_secret_key


def parse_args():
    parser = argparse.ArgumentParser(
        description="Serwer sprzętowy TDC (TIA-V110): backend Serial + REST API (TLS 1.3) + panel WWW offline."
    )
    parser.add_argument("--config", default="config.json", help="Ścieżka do pliku config.json")
    parser.add_argument("--host", default=None, help="Adres nasłuchiwania (nadpisuje config.json)")
    parser.add_argument("--port", type=int, default=None, help="Port TCP (nadpisuje config.json)")
    parser.add_argument("--tls-cert", default=None, help="Ścieżka do certyfikatu PEM (nadpisuje config.json)")
    parser.add_argument("--tls-key", default=None, help="Ścieżka do klucza prywatnego PEM (nadpisuje config.json)")
    parser.add_argument(
        "--no-tls",
        action="store_true",
        help="Wyłącz szyfrowanie TLS 1.3 (tryb awaryjny HTTP — niezalecane w sieci)",
    )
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

    api_cfg = cfg["api"]
    tls_enabled = bool(api_cfg.get("tls_enabled", True)) and not args.no_tls
    cert_path = args.tls_cert or api_cfg.get("tls_cert", "certs/server.crt")
    key_path = args.tls_key or api_cfg.get("tls_key", "certs/server.key")
    token_ttl_s = int(api_cfg.get("token_ttl_seconds", 43200))
    login_max_attempts = int(api_cfg.get("login_max_attempts", 5))
    login_lockout_s = int(api_cfg.get("login_lockout_seconds", 300))

    ssl_ctx = None
    if tls_enabled:
        cert_path, key_path = ensure_tls_certificate(cert_path=cert_path, key_path=key_path)
        ssl_ctx = build_tls13_server_context(cert_path=cert_path, key_path=key_path)

    secret_key = resolve_secret_key(api_cfg.get("secret_key"))

    app = create_app(
        controller=controller,
        storage=storage,
        secret_key=secret_key,
        token_ttl_seconds=token_ttl_s,
        login_max_attempts=login_max_attempts,
        login_lockout_seconds=login_lockout_s,
        tls_enabled=tls_enabled,
    )

    host = args.host or api_cfg["host"]
    port = args.port or int(api_cfg["port"])
    debug = bool(api_cfg.get("debug", False))
    scheme = "https" if tls_enabled else "http"
    tls_desc = f"TLS 1.3 ({os.path.abspath(cert_path)})" if tls_enabled else "WYŁĄCZONY (HTTP)"

    print("===========================================================")
    print("        SERWER SPRZĘTOWY TDC (TIA-V110) - START            ")
    print("===========================================================")
    print(f"  Tryb urządzenia : {controller.device.mode_name.upper()}")
    print(f"  Port szeregowy  : {cfg['device']['port']} @ {cfg['device']['baudrate']} bps")
    print(f"  Aktywne kanały  : {cfg['measurement']['active_channels']} (z {cfg['measurement']['available_channels']})")
    print(f"  Panel WWW / API : {scheme}://{host}:{port}")
    print(f"  Szyfrowanie     : {tls_desc}")
    print(f"  Limit logowania : {login_max_attempts} prób / blokada {login_lockout_s} s | TTL tokenu: {token_ttl_s} s")
    print(f"  Katalog danych  : {os.path.abspath(cfg['storage']['output_dir'])}")
    print("===========================================================")

    try:
        app.run(
            host=host,
            port=port,
            debug=debug,
            use_reloader=False,
            threaded=True,
            ssl_context=ssl_ctx,
        )
    finally:
        controller.shutdown()


if __name__ == "__main__":
    main()
