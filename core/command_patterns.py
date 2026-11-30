"""Wzorce odpowiedzi i walidacja komend dla PIK Time Systems TIA-V110."""

import re
from typing import Optional

COMMAND_REGEX_MAP = {
    "calib": r"^Calibration successful\r?\n?$",
    "setIP": r"^\d{1,3}(\.\d{1,3}){3} \d{1,3}(\.\d{1,3}){3}\r?\n?$|^OK\r?\n?$",
    "getIP": r"^\d{1,3}(\.\d{1,3}){3} \d{1,3}(\.\d{1,3}){3}\r?\n?$",
    "setThresh": r"^OK\r?\n?$",
    "getThresh": r"^(?:\d+\r?\n)?([0-9]+(?:\.[0-9]+)?)\r?\n?$",
    "edge": r"^OK\r?\n?$",
    "setRefClk": r"^OK\r?\n?$",
    "getRefClk": r"^(int|ext)\r?\n?$",
    "measModeTI": r"^TimeInterval mode set\r?\n?$|^OK\r?\n?$",
    "measStart": r"^OK\r?\n?$",
    "measStop": r"^OK\r?\n?$",
    "dataCnt": r"^\d+\r?\n?$",
    "DataCnt": r"^\d+\r?\n?$",
    "dataCNT": r"^\d+\r?\n?$",
    "dataRd": r"^(?:(?:[0-9A-Fa-f]{2}\s+[0-9A-Fa-f]{8}\s+[0-9A-Fa-f]{12}\s+[0-9A-Fa-f]{4}\r?\n?)+|Too much data to read, please use dataCnt command first\.?)\r?\n?$",
    "tiRd": r".*",
    "help": r".*",
}


def get_regex_pattern(command: str) -> str:
    """Zwraca oczekiwany wzorzec regex dla danej komendy TIA-V110."""
    if not command:
        return r".*"
    cmd_name = command.strip().split()[0]
    return COMMAND_REGEX_MAP.get(cmd_name, r".*")


def parse_threshold_response(response: str) -> Optional[float]:
    """Wyciąga wartość napięcia progu (V) z odpowiedzi komendy getThresh."""
    if not response:
        return None
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*$", response.strip())
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def parse_data_count_response(response: str) -> int:
    """Wyciąga liczbę próbek oczekujących w buforze z odpowiedzi dataCnt."""
    if not response:
        return 0
    match = re.search(r"\d+", response)
    return int(match.group(0)) if match else 0


def parse_ref_clk_response(response: str) -> Optional[str]:
    """Wyciąga tryb zegara referencyjnego ('int' lub 'ext') z odpowiedzi getRefClk."""
    if not response:
        return None
    match = re.search(r"\b(int|ext)\b", response.lower())
    return match.group(1) if match else None
