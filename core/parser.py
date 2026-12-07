"""Parser ramek HEX TIA-V110 z wątkowo-bezpieczną precyzją Decimal (35 cyfr) w nanosekundach."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
import re
from typing import Any, Dict, List, Optional, Sequence

DECIMAL_PREC = 35
MAX_TS_CNT = 0x3FFFFFFFFFF  # 42-bitowy licznik zgrubny TIA-V110
FINE_DIVISOR = Decimal(2 ** 14)

with localcontext() as _ctx:
    _ctx.prec = DECIMAL_PREC
    CLOCK_FACTOR = Decimal("1") / Decimal("0.55")  # ~1.8181818... ns na takt

FRAME_PATTERN = re.compile(
    r"([0-9A-Fa-f]{2})\s+([0-9A-Fa-f]{8})\s+([0-9A-Fa-f]{12})\s+([0-9A-Fa-f]{4})"
)


@dataclass(frozen=True)
class RawFrame:
    channel: int
    event_cnt: int
    ts_cnt: int
    ts_fine: int
    raw_hex: str


@dataclass(frozen=True)
class ParsedMeasurement:
    channel: int
    event_cnt: int
    ts_cnt: int
    ts_fine: int
    overflow_count: int
    parsed_value_ns: Decimal
    raw_hex: str


def compute_timestamp_ns(ts_cnt: int, ts_fine: int, overflow_count: int = 0) -> Decimal:
    """
    Przelicza licznik zgrubny i dokładny TIA-V110 na czas w nanosekundach (Decimal).
    Używa jawnego localcontext(prec=35), więc daje identyczną precyzję w każdym wątku.
    """
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        total_cnt = Decimal(ts_cnt) + Decimal(overflow_count) * Decimal(MAX_TS_CNT + 1)
        clock_factor = Decimal("1") / Decimal("0.55")
        return (total_cnt + (Decimal(ts_fine) / FINE_DIVISOR)) * clock_factor


def parse_raw_frames(raw_string: str) -> List[RawFrame]:
    """Parsuje surowy ciąg odpowiedzi `dataRd ... hex` na listę struktur RawFrame."""
    if not raw_string:
        return []

    frames: List[RawFrame] = []
    for match in FRAME_PATTERN.finditer(raw_string):
        try:
            channel = int(match.group(1), 16)
            event_cnt = int(match.group(2), 16)
            ts_cnt = int(match.group(3), 16)
            ts_fine = int(match.group(4), 16)
            frames.append(
                RawFrame(
                    channel=channel,
                    event_cnt=event_cnt,
                    ts_cnt=ts_cnt,
                    ts_fine=ts_fine,
                    raw_hex=match.group(0).upper(),
                )
            )
        except (ValueError, TypeError):
            continue
    return frames


def parse_raw_data(
    raw_string: str,
    last_ts_by_channel: Optional[Dict[int, int]] = None,
    overflow_by_channel: Optional[Dict[int, int]] = None,
) -> List[ParsedMeasurement]:
    """Parsuje ramki HEX i przelicza na nanosekundy z opcjonalnym śledzeniem przepełnienia licznika."""
    frames = parse_raw_frames(raw_string)
    results: List[ParsedMeasurement] = []

    for frame in frames:
        try:
            overflow_count = 0
            if last_ts_by_channel is not None and overflow_by_channel is not None:
                prev_ts = last_ts_by_channel.get(frame.channel)
                overflow_count = overflow_by_channel.get(frame.channel, 0)
                if prev_ts is not None and frame.ts_cnt < prev_ts:
                    overflow_count += 1
                last_ts_by_channel[frame.channel] = frame.ts_cnt
                overflow_by_channel[frame.channel] = overflow_count

            parsed_ns = compute_timestamp_ns(frame.ts_cnt, frame.ts_fine, overflow_count)
            results.append(
                ParsedMeasurement(
                    channel=frame.channel,
                    event_cnt=frame.event_cnt,
                    ts_cnt=frame.ts_cnt,
                    ts_fine=frame.ts_fine,
                    overflow_count=overflow_count,
                    parsed_value_ns=parsed_ns,
                    raw_hex=frame.raw_hex,
                )
            )
        except (ValueError, TypeError, InvalidOperation):
            continue

    return results


def _to_decimal(val: Any) -> Decimal:
    if isinstance(val, Decimal):
        return val
    return Decimal(str(val))


def compute_pair_differences(
    samples_a: Sequence[Dict[str, Any]],
    samples_b: Sequence[Dict[str, Any]],
    subtract_mean: bool = False,
) -> Dict[str, Any]:
    """
    Oblicza różnice (A - B) w nanosekundach dla dwóch kanałów w pełnej precyzji Decimal (35 cyfr),
    włącznie ze średnią, min/max oraz odchyleniem standardowym (`Decimal.sqrt()`).
    """
    pair_count = min(len(samples_a), len(samples_b))
    if pair_count == 0:
        return {
            "points": [],
            "count": 0,
            "mean_ns": None,
            "mean_float": None,
            "std_ns": None,
            "std_ns_exact": None,
            "min_ns": None,
            "max_ns": None,
            "subtract_mean": subtract_mean,
        }

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        raw_diffs: List[Decimal] = []
        entries: List[Dict[str, Any]] = []

        for idx in range(pair_count):
            sa = samples_a[idx]
            sb = samples_b[idx]
            va = _to_decimal(sa["parsed_value"])
            vb = _to_decimal(sb["parsed_value"])
            diff = va - vb
            raw_diffs.append(diff)
            entries.append(
                {
                    "index": idx + 1,
                    "timestamp": sa.get("timestamp") or sb.get("timestamp"),
                    "value_a_ns": str(va),
                    "value_b_ns": str(vb),
                    "diff_ns": diff,
                }
            )

        mean_dec = sum(raw_diffs, Decimal("0")) / Decimal(pair_count)
        min_dec = min(raw_diffs)
        max_dec = max(raw_diffs)

        if pair_count > 1:
            variance = sum(((d - mean_dec) ** 2 for d in raw_diffs), Decimal("0")) / Decimal(pair_count)
            std_dec = variance.sqrt() if variance > 0 else Decimal("0")
        else:
            std_dec = Decimal("0")

        points = []
        for item in entries:
            d = item["diff_ns"]
            display_diff = (d - mean_dec) if subtract_mean else d
            points.append(
                {
                    "index": item["index"],
                    "timestamp": item["timestamp"],
                    "value_a_ns": item["value_a_ns"],
                    "value_b_ns": item["value_b_ns"],
                    "diff_ns": str(d),
                    "plot_value_ns": float(display_diff),
                }
            )

        return {
            "points": points,
            "count": pair_count,
            "mean_ns": str(mean_dec),
            "mean_float": float(mean_dec),
            "std_ns": round(float(std_dec), 6),
            "std_ns_exact": str(std_dec),
            "min_ns": str(min_dec),
            "max_ns": str(max_dec),
            "subtract_mean": subtract_mean,
        }


def compute_detrended(
    samples: Sequence[Dict[str, Any]],
    period_ns: int | Decimal = 1_000_000_000,
) -> List[Dict[str, Any]]:
    """
    Usuwa liniowy trend okresowy (np. 1 PPS = 1_000_000_000 ns) względem pierwszej próbki
    w precyzji Decimal (35 cyfr), aby wyeksponować dryft i jitter zegara w nanosekundach.
    """
    if not samples:
        return []

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        period = _to_decimal(period_ns)
        base = _to_decimal(samples[0]["parsed_value"])
        result = []

        for idx, sample in enumerate(samples):
            val = _to_decimal(sample["parsed_value"])
            detrended = val - (base + Decimal(idx) * period)
            enriched = dict(sample)
            enriched["index"] = idx + 1
            enriched["value_float"] = float(val)
            enriched["detrended_ns"] = str(detrended)
            enriched["detrended_float"] = float(detrended)
            result.append(enriched)

        return result
