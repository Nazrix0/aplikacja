"""Importer plików pomiarowych (CSV, TXT przeliczone, TXT surowe HEX) do pełnej analizy w Archiwum."""

from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation, localcontext
import io
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.parser import (
    DECIMAL_PREC,
    FRAME_PATTERN,
    decimal_to_plain_str,
    parse_raw_data,
)

CHANNEL_NAME_PATTERN = re.compile(r"(?:^|[^a-zA-Z0-9])(?:ch|channel|in|input)[_\-\s]?([1-6])(?:[^0-9]|$)", re.IGNORECASE)
NUMBER_LINE_PATTERN = re.compile(r"^[+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:[eE][+-]?\d+)?$")


def infer_channel_from_filename(filename: str, fallback: int = 1) -> int:
    """Wykrywa numer kanału (1..6) z nazwy pliku, np. 'sesja_9_przeliczone_ch2.txt' -> 2."""
    base = os.path.basename(filename or "")
    m = CHANNEL_NAME_PATTERN.search(base)
    if m:
        ch = int(m.group(1))
        if 1 <= ch <= 6:
            return ch
    return max(1, min(6, int(fallback)))


def _parse_decimal_cell(raw: str) -> Optional[Decimal]:
    cleaned = (raw or "").strip().replace(" ", "").replace(",", ".")
    if not cleaned:
        return None
    try:
        with localcontext() as ctx:
            ctx.prec = DECIMAL_PREC
            return Decimal(cleaned)
    except InvalidOperation:
        return None


def _parse_int_cell(raw: Any, default: int = 0) -> int:
    try:
        s = str(raw).strip()
        return int(s) if s else default
    except (ValueError, TypeError):
        return default


def _parse_csv_text(text: str, default_channel: int, default_timestamp: str) -> List[Dict[str, Any]]:
    """
    Parsuje plik CSV:
    - eksportowany z tej aplikacji (`channel`, `parsed_value_ns`, `timestamp_utc`, `event_cnt`, `ts_cnt`, `ts_fine`, `overflow_count`, `raw_hex`),
    - albo ogólny CSV z kolumną wartości (`parsed_value`, `value_ns`, `time_ns`, `ns`, albo pierwszą kolumną liczbową)
      lub wielokolumnowy `ch1, ch2, ...`.
    """
    sample = text[:4096]
    delimiter = ","
    if sample.count(";") > sample.count(","):
        delimiter = ";"
    elif sample.count("\t") > sample.count(","):
        delimiter = "\t"

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    raw_rows = [row for row in reader if row and any(cell.strip() for cell in row)]
    if not raw_rows:
        return []

    header_lower = [c.strip().lower().lstrip("\ufeff") for c in raw_rows[0]]
    has_header = any(
        any(tok in col for tok in ("channel", "parsed", "value", "time", "ts_", "raw", "ch1", "ch2", "ns", "id"))
        for col in header_lower
    )

    records: List[Dict[str, Any]] = []

    if has_header:
        data_rows = raw_rows[1:]
        col_idx = {name: i for i, name in enumerate(header_lower)}

        # Przypadek 1: wielokolumnowy CSV z kolumnami ch1, ch2, ...
        multi_ch_cols: List[Tuple[int, int]] = []
        for idx, col in enumerate(header_lower):
            m = re.match(r"^(?:ch|channel|in|input)[_\s]?([1-6])(?:[_\s]?ns)?$", col)
            if m:
                multi_ch_cols.append((int(m.group(1)), idx))

        ts_col = next((col_idx[k] for k in ("timestamp_utc", "timestamp", "time", "czas") if k in col_idx), None)

        if multi_ch_cols and "parsed_value_ns" not in col_idx and "parsed_value" not in col_idx:
            for r in data_rows:
                ts_val = r[ts_col].strip() if (ts_col is not None and ts_col < len(r) and r[ts_col].strip()) else default_timestamp
                for ch, c_i in multi_ch_cols:
                    if c_i >= len(r):
                        continue
                    dec = _parse_decimal_cell(r[c_i])
                    if dec is not None:
                        records.append(
                            {
                                "timestamp": ts_val,
                                "channel": ch,
                                "event_cnt": 0,
                                "ts_cnt": 0,
                                "ts_fine": 0,
                                "overflow_count": 0,
                                "raw_data": "",
                                "parsed_value": decimal_to_plain_str(dec),
                            }
                        )
            return records

        # Przypadek 2: standardowy eksport naszej aplikacji / pojedyncza kolumna wartości
        val_col = next(
            (
                col_idx[k]
                for k in (
                    "parsed_value_ns",
                    "parsed_value",
                    "value_ns",
                    "timestamp_ns",
                    "time_ns",
                    "value",
                    "wartosc",
                    "ns",
                )
                if k in col_idx
            ),
            None,
        )
        ch_col = next((col_idx[k] for k in ("channel", "ch", "kanal", "input") if k in col_idx), None)
        ev_col = col_idx.get("event_cnt")
        tsc_col = col_idx.get("ts_cnt")
        tsf_col = col_idx.get("ts_fine")
        ovf_col = col_idx.get("overflow_count")
        raw_col = next((col_idx[k] for k in ("raw_hex", "raw_data", "raw") if k in col_idx), None)

        if val_col is None:
            # Spróbuj znaleźć ostatnią kolumnę zawierającą liczby w pierwszym wierszu danych
            if data_rows:
                for i in range(len(data_rows[0]) - 1, -1, -1):
                    if _parse_decimal_cell(data_rows[0][i]) is not None:
                        val_col = i
                        break

        if val_col is None:
            return []

        for r in data_rows:
            if val_col >= len(r):
                continue
            dec = _parse_decimal_cell(r[val_col])
            if dec is None:
                continue
            ch = _parse_int_cell(r[ch_col], default_channel) if (ch_col is not None and ch_col < len(r)) else default_channel
            if ch < 1 or ch > 6:
                ch = default_channel
            ts_val = r[ts_col].strip() if (ts_col is not None and ts_col < len(r) and r[ts_col].strip()) else default_timestamp
            records.append(
                {
                    "timestamp": ts_val,
                    "channel": ch,
                    "event_cnt": _parse_int_cell(r[ev_col], 0) if (ev_col is not None and ev_col < len(r)) else 0,
                    "ts_cnt": _parse_int_cell(r[tsc_col], 0) if (tsc_col is not None and tsc_col < len(r)) else 0,
                    "ts_fine": _parse_int_cell(r[tsf_col], 0) if (tsf_col is not None and tsf_col < len(r)) else 0,
                    "overflow_count": _parse_int_cell(r[ovf_col], 0) if (ovf_col is not None and ovf_col < len(r)) else 0,
                    "raw_data": r[raw_col].strip() if (raw_col is not None and raw_col < len(r)) else "",
                    "parsed_value": decimal_to_plain_str(dec),
                }
            )
        return records

    # Brak nagłówka: 1 lub 2 kolumny liczbowe (np. "channel,value_ns" lub samo "value_ns")
    for r in raw_rows:
        if len(r) == 1:
            dec = _parse_decimal_cell(r[0])
            if dec is not None:
                records.append(
                    {
                        "timestamp": default_timestamp,
                        "channel": default_channel,
                        "event_cnt": 0,
                        "ts_cnt": 0,
                        "ts_fine": 0,
                        "overflow_count": 0,
                        "raw_data": "",
                        "parsed_value": decimal_to_plain_str(dec),
                    }
                )
        elif len(r) >= 2:
            c0 = _parse_int_cell(r[0], -1)
            dec1 = _parse_decimal_cell(r[1])
            if 1 <= c0 <= 6 and dec1 is not None:
                records.append(
                    {
                        "timestamp": default_timestamp,
                        "channel": c0,
                        "event_cnt": 0,
                        "ts_cnt": 0,
                        "ts_fine": 0,
                        "overflow_count": 0,
                        "raw_data": "",
                        "parsed_value": decimal_to_plain_str(dec1),
                    }
                )
            else:
                dec0 = _parse_decimal_cell(r[0])
                if dec0 is not None:
                    records.append(
                        {
                            "timestamp": default_timestamp,
                            "channel": default_channel,
                            "event_cnt": 0,
                            "ts_cnt": 0,
                            "ts_fine": 0,
                            "overflow_count": 0,
                            "raw_data": "",
                            "parsed_value": decimal_to_plain_str(dec0),
                        }
                    )
    return records


def parse_single_file(
    filename: str,
    content_bytes: bytes,
    default_channel: int = 1,
    default_timestamp: str = "",
) -> Tuple[List[Dict[str, Any]], str]:
    """
    Rozpoznaje format pojedynczego pliku (RAW HEX / CSV / TXT przeliczone) i zwraca (rekordy, wykryty_format).
    """
    text = content_bytes.decode("utf-8", errors="replace").lstrip("\ufeff")
    if not text.strip():
        return [], "empty"

    inferred_ch = infer_channel_from_filename(filename, fallback=default_channel)
    ext = os.path.splitext(filename or "")[1].lower()

    # 1. Sprawdź czy plik zawiera surowe ramki HEX TIA-V110 (np. sesja_..._raw_ch1.txt)
    if ext != ".csv":
        hex_matches = list(FRAME_PATTERN.finditer(text[:8192]))
        if hex_matches:
            last_ts: Dict[int, int] = {}
            overflows: Dict[int, int] = {}
            parsed = parse_raw_data(text, last_ts_by_channel=last_ts, overflow_by_channel=overflows)
            if parsed:
                records = [
                    {
                        "timestamp": default_timestamp,
                        "channel": m.channel if 1 <= m.channel <= 6 else inferred_ch,
                        "event_cnt": m.event_cnt,
                        "ts_cnt": m.ts_cnt,
                        "ts_fine": m.ts_fine,
                        "overflow_count": m.overflow_count,
                        "raw_data": m.raw_hex,
                        "parsed_value": decimal_to_plain_str(m.parsed_value_ns),
                    }
                    for m in parsed
                ]
                return records, "raw_hex"

    # 2. Sprawdź CSV (po rozszerzeniu lub obecności separatorów kolumn)
    first_lines = [ln.strip() for ln in text.splitlines()[:5] if ln.strip()]
    looks_like_csv = ext == ".csv" or any(
        ("," in ln or ";" in ln or "\t" in ln) and not ln.startswith("PRZELICZONA") and not ln.startswith("SUROWE")
        for ln in first_lines
    )
    if looks_like_csv:
        csv_records = _parse_csv_text(text, default_channel=inferred_ch, default_timestamp=default_timestamp)
        if csv_records:
            return csv_records, "csv"

    # 3. TXT z przeliczonymi wartościami w ns (1 liczba na linię, np. sesja_..._przeliczone_ch1.txt)
    txt_records: List[Dict[str, Any]] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("-"):
            continue
        if NUMBER_LINE_PATTERN.match(s):
            dec = _parse_decimal_cell(s)
            if dec is not None:
                txt_records.append(
                    {
                        "timestamp": default_timestamp,
                        "channel": inferred_ch,
                        "event_cnt": 0,
                        "ts_cnt": 0,
                        "ts_fine": 0,
                        "overflow_count": 0,
                        "raw_data": "",
                        "parsed_value": decimal_to_plain_str(dec),
                    }
                )
    if txt_records:
        return txt_records, "txt_ns"

    # Ostateczny fallback: spróbuj jako CSV nawet dla nietypowego rozszerzenia
    fallback_csv = _parse_csv_text(text, default_channel=inferred_ch, default_timestamp=default_timestamp)
    if fallback_csv:
        return fallback_csv, "csv"

    return [], "unknown"


def parse_uploaded_files(
    files: Sequence[Tuple[str, bytes]],
    default_channel: int = 1,
    default_timestamp: str = "",
) -> Dict[str, Any]:
    """Parsuje jeden lub wiele przesłanych plików i łączy je w spójną paczkę do zapisu jako sesja."""
    all_records: List[Dict[str, Any]] = []
    files_summary: List[Dict[str, Any]] = []
    channels_seen = set()

    for idx, (fname, data) in enumerate(files):
        # Jeśli przesłano wiele plików bez "_chX" w nazwie, przypisz kolejne kanały (default_channel + idx)
        fallback_ch = default_channel if len(files) == 1 else min(6, default_channel + idx)
        recs, fmt = parse_single_file(
            filename=fname,
            content_bytes=data,
            default_channel=fallback_ch,
            default_timestamp=default_timestamp,
        )
        if not recs:
            raise ValueError(
                f"Plik '{fname}' nie zawiera rozpoznawalnych danych pomiarowych "
                "(obsługiwane: CSV z eksportu, TXT przeliczone [ns], TXT surowe HEX)."
            )
        for r in recs:
            channels_seen.add(int(r["channel"]))
        all_records.extend(recs)
        files_summary.append({"filename": fname, "format": fmt, "count": len(recs)})

    if not all_records:
        raise ValueError("Nie przesłano żadnych danych do zaimportowania.")

    return {
        "records": all_records,
        "channels": sorted(channels_seen),
        "total_count": len(all_records),
        "files": files_summary,
    }
