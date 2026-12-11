"""Zarządzanie konfiguracją JSON (bezpieczne dla wątków, z domyślnymi wartościami)."""

from __future__ import annotations

import copy
import json
import os
import threading
from typing import Any, Dict

DEFAULT_CONFIG: Dict[str, Any] = {
    "device": {
        "mode": "serial",
        "port": "COM14",
        "baudrate": 115200,
        "timeout": 1.0,
        "command_delay": 0.05,
        "data_cnt_command": "dataCnt",
    },
    "measurement": {
        "available_channels": [1, 2, 3, 4, 5, 6],
        "active_channels": [1, 2],
        "thresholds": {str(i): 0.8 for i in range(1, 7)},
        "edges": {str(i): "r" for i in range(1, 7)},
        "ref_clk": "int",
        "mode": "TI",
        "read_interval": 0.05,
        "detrend_period_ns": 1_000_000_000,
    },
    "storage": {
        "output_dir": "wyniki_pomiarow",
        "db_filename": "baza_lokalna.db",
        "save_txt_files": True,
    },
    "api": {
        "host": "0.0.0.0",
        "port": 5000,
        "debug": False,
        "secret_key": "tdc-local-secret-change-me",
        "tls_enabled": True,
        "tls_cert": "certs/server.crt",
        "tls_key": "certs/server.key",
        "token_ttl_seconds": 43200,
        "login_max_attempts": 5,
        "login_lockout_seconds": 300,
    },
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class ConfigManager:
    """Thread-safe odczyt i zapis pliku config.json."""

    def __init__(self, path: str = "config.json", initial_data: Dict[str, Any] | None = None):
        self.path = path
        self._lock = threading.RLock()
        if initial_data is not None:
            self._data = _deep_merge(DEFAULT_CONFIG, initial_data)
        else:
            self._data = self._load_from_disk()

    def _load_from_disk(self) -> Dict[str, Any]:
        if not os.path.exists(self.path):
            return copy.deepcopy(DEFAULT_CONFIG)
        with open(self.path, "r", encoding="utf-8") as f:
            loaded = json.load(f)

        # Migracja starszego formatu config.json (sekcja "serial" -> "device")
        if "serial" in loaded and "device" not in loaded:
            loaded["device"] = dict(loaded["serial"])
        if "measurement" in loaded and "channels" in loaded["measurement"]:
            old_channels = loaded["measurement"]["channels"]
            if isinstance(old_channels, list) and "active_channels" not in loaded["measurement"]:
                loaded["measurement"]["active_channels"] = [int(c) for c in old_channels]

        return _deep_merge(DEFAULT_CONFIG, loaded)

    def get(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def update(self, patch: Dict[str, Any], persist: bool = True) -> Dict[str, Any]:
        with self._lock:
            self._data = _deep_merge(self._data, patch)
            if persist and self.path:
                self._save_to_disk()
            return copy.deepcopy(self._data)

    def set_value(self, section: str, key: str, value: Any, persist: bool = True) -> Dict[str, Any]:
        with self._lock:
            if section not in self._data or not isinstance(self._data[section], dict):
                self._data[section] = {}
            self._data[section][key] = copy.deepcopy(value)
            if persist and self.path:
                self._save_to_disk()
            return copy.deepcopy(self._data)

    def _save_to_disk(self) -> None:
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{self.path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, self.path)
