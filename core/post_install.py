"""Skrypt weryfikacji po instalacji: foldery użytkowników, port OS, sanity-check i pytest."""

from __future__ import annotations

import os
import platform
import subprocess
import sys

from core.config import ConfigManager
from core.device import detect_serial_port, list_available_serial_ports
from core.storage import MeasurementStorage
from users import USERS


def prepare_environment(config_path: str = "config.json") -> int:
    print("===========================================================")
    print("         WERYFIKACJA ŚRODOWISKA PO INSTALACJI              ")
    print("===========================================================")
    print(f"  System operacyjny : {platform.system()} {platform.release()}")
    print(f"  Python            : {sys.version.split()[0]} ({sys.executable})")

    # 1. Konfiguracja i dostosowanie domyślnego portu pod system operacyjny
    cfg_mgr = ConfigManager(config_path)
    cfg = cfg_mgr.get()
    current_port = str(cfg["device"].get("port", ""))
    is_linux = platform.system().lower() == "linux"
    if is_linux and current_port.upper().startswith("COM"):
        detected = detect_serial_port()
        new_port = detected or "auto"
        cfg_mgr.set_value("device", "port", new_port, persist=True)
        print(f"  Port szeregowy    : zmieniono domyślny '{current_port}' -> '{new_port}' (Linux)")
    else:
        print(f"  Port szeregowy    : {current_port}")

    # 2. Wykryte porty w systemie
    ports = list_available_serial_ports()
    if ports:
        print("  Wykryte porty     : " + ", ".join(p["device"] for p in ports))
    else:
        print("  Wykryte porty     : brak (możesz uruchomić serwer w trybie --mock)")

    # 3. Tworzenie katalogów pomiarowych dla wszystkich użytkowników z users.py
    storage = MeasurementStorage(
        output_dir=cfg["storage"]["output_dir"],
        db_filename=cfg["storage"].get("db_filename", "baza_lokalna.db"),
    )
    created_folders = []
    for user in USERS:
        folder = storage.get_user_folder(user.get("folder", user["username"]))
        created_folders.append(folder)
    storage.close_all()
    print(f"  Katalogi userów   : gotowe ({len(created_folders)} użytkowników w {os.path.abspath(cfg['storage']['output_dir'])})")

    # 4. Ostrzeżenie o błędnej zmiennej środowiskowej MPLBACKEND (np. MPLBACKEND=ggplot)
    env = os.environ.copy()
    raw_mpl = env.get("MPLBACKEND", "").strip()
    if raw_mpl and raw_mpl.lower() == "ggplot":
        print(
            "  [UWAGA] Masz ustawioną błędną zmienną środowiskową MPLBACKEND='ggplot' "
            "(to styl, nie backend Matplotlib). Usuń ją z ~/.bashrc (unset MPLBACKEND)."
        )
    env["MPLBACKEND"] = "Agg"

    # 5. Uruchomienie testów automatycznych pytest
    print("\n[Testy] Uruchamianie pakietu weryfikacyjnego pytest...")
    result = subprocess.run([sys.executable, "-m", "pytest", "-q"], env=env, check=False)
    if result.returncode == 0:
        print("\n[OK] Weryfikacja zakończona pomyślnie — wszystkie testy przeszły!")
    else:
        print("\n[BŁĄD] Część testów nie przeszła! Sprawdź powyższe logi.", file=sys.stderr)
    return result.returncode


if __name__ == "__main__":
    sys.exit(prepare_environment())
