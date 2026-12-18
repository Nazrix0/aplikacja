"""Parser ramek HEX TIA-V110 z wątkowo-bezpieczną precyzją Decimal (35 cyfr) w nanosekundach."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext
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


def decimal_to_plain_str(val: Decimal) -> str:
    """
    Konwertuje Decimal na pełny zapis dziesiętny BEZ notacji naukowej (np. '0.000000123' zamiast '1.23E-7'),
    usuwając zbędne zera na końcu części ułamkowej.
    """
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        if val == 0:
            return "0"
        s = format(val, "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return s or "0"


def _estimate_median_step_ns(values: Sequence[Decimal]) -> Optional[Decimal]:
    if len(values) < 2:
        return None
    diffs = sorted(values[i] - values[i - 1] for i in range(1, min(len(values), 200)) if values[i] > values[i - 1])
    if not diffs:
        return None
    return diffs[len(diffs) // 2]


def pair_samples_by_time(
    samples_a: Sequence[Dict[str, Any]],
    samples_b: Sequence[Dict[str, Any]],
    max_diff_ns: Optional[Decimal] = None,
) -> tuple[List[tuple[Dict[str, Any], Dict[str, Any], Decimal]], Dict[str, Any]]:
    """
    Paruje impulsy dwóch kanałów po najbliższym znaczniku czasu (w precyzji Decimal),
    odpornie na zgubiony impuls lub przesunięcie o 1 okres na starcie pomiaru.
    """
    n_a = len(samples_a)
    n_b = len(samples_b)
    if n_a == 0 or n_b == 0:
        return [], {
            "matched": 0,
            "unmatched_a": n_a,
            "unmatched_b": n_b,
            "tolerance_ns": str(max_diff_ns) if max_diff_ns is not None else None,
        }

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        vals_a = [_to_decimal(s["parsed_value"]) for s in samples_a]
        vals_b = [_to_decimal(s["parsed_value"]) for s in samples_b]

        if max_diff_ns is not None:
            tolerance = _to_decimal(max_diff_ns)
        else:
            step = _estimate_median_step_ns(vals_a) or _estimate_median_step_ns(vals_b)
            # 0.55 okresu obejmuje dowolne stałe przesunięcie fazowe (do ±0.5 okresu),
            # a jednocześnie nadal odrzuca zgubiony impuls (skok o >= 1.0 okresu).
            tolerance = (step * Decimal("0.55")) if step is not None else Decimal("550000000")

        # Pojedyncza para próbek: sparuj bezpośrednio, jeśli mieści się w tolerancji
        paired: List[tuple[Dict[str, Any], Dict[str, Any], Decimal]] = []
        i = 0
        j = 0
        unmatched_a = 0
        unmatched_b = 0

        while i < n_a and j < n_b:
            va = vals_a[i]
            vb = vals_b[j]
            diff = va - vb
            abs_diff = abs(diff)

            if abs_diff <= tolerance:
                # Sprawdź czy następna próbka z którejś strony nie pasuje znacznie lepiej
                if i + 1 < n_a and abs(vals_a[i + 1] - vb) < abs_diff:
                    unmatched_a += 1
                    i += 1
                    continue
                if j + 1 < n_b and abs(va - vals_b[j + 1]) < abs_diff:
                    unmatched_b += 1
                    j += 1
                    continue

                paired.append((samples_a[i], samples_b[j], diff))
                i += 1
                j += 1
            elif va < vb:
                unmatched_a += 1
                i += 1
            else:
                unmatched_b += 1
                j += 1

        unmatched_a += n_a - i
        unmatched_b += n_b - j

        return paired, {
            "matched": len(paired),
            "unmatched_a": unmatched_a,
            "unmatched_b": unmatched_b,
            "tolerance_ns": str(tolerance),
        }


def compute_pair_differences(
    samples_a: Sequence[Dict[str, Any]],
    samples_b: Sequence[Dict[str, Any]],
    subtract_mean: bool = False,
    max_diff_ns: Optional[Decimal] = None,
    offset_ns: Optional[Decimal | str | float | int] = None,
) -> Dict[str, Any]:
    """
    Oblicza różnice (A - B) w nanosekundach dla dwóch kanałów w pełnej precyzji Decimal (35 cyfr),
    parując impulsy po czasie (odpornie na zgubione impulsy i przesunięcie startu).
    Jeśli `subtract_mean=True`, odejmuje obliczoną średnią.
    W przeciwnym razie, jeśli podano `offset_ns`, odejmuje stały ręczny offset bez uśredniania.
    """
    paired, pair_stats = pair_samples_by_time(samples_a, samples_b, max_diff_ns=max_diff_ns)
    pair_count = len(paired)

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        if offset_ns is None or str(offset_ns).strip() == "":
            offset_dec = Decimal("0")
        else:
            offset_dec = _to_decimal(str(offset_ns).strip().replace(" ", "").replace(",", "."))

    if pair_count == 0:
        return {
            "points": [],
            "count": 0,
            "unmatched_a": pair_stats["unmatched_a"],
            "unmatched_b": pair_stats["unmatched_b"],
            "tolerance_ns": pair_stats["tolerance_ns"],
            "mean_ns": None,
            "mean_float": None,
            "std_ns": None,
            "std_ns_exact": None,
            "min_ns": None,
            "max_ns": None,
            "subtract_mean": subtract_mean,
            "offset_ns": decimal_to_plain_str(offset_dec),
        }

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        raw_diffs: List[Decimal] = []
        entries: List[Dict[str, Any]] = []

        for idx, (sa, sb, diff) in enumerate(paired):
            raw_diffs.append(diff)
            entries.append(
                {
                    "index": idx + 1,
                    "timestamp": sa.get("timestamp") or sb.get("timestamp"),
                    "value_a_ns": str(sa["parsed_value"]),
                    "value_b_ns": str(sb["parsed_value"]),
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
            if subtract_mean:
                display_diff = d - mean_dec
            elif offset_dec != 0:
                display_diff = d - offset_dec
            else:
                display_diff = d
            points.append(
                {
                    "index": item["index"],
                    "timestamp": item["timestamp"],
                    "value_a_ns": item["value_a_ns"],
                    "value_b_ns": item["value_b_ns"],
                    "diff_ns": decimal_to_plain_str(d),
                    "display_diff_ns": decimal_to_plain_str(display_diff),
                    "plot_value_ns": float(display_diff),
                }
            )

        return {
            "points": points,
            "count": pair_count,
            "unmatched_a": pair_stats["unmatched_a"],
            "unmatched_b": pair_stats["unmatched_b"],
            "tolerance_ns": pair_stats["tolerance_ns"],
            "mean_ns": decimal_to_plain_str(mean_dec),
            "mean_float": float(mean_dec),
            "std_ns": round(float(std_dec), 6),
            "std_ns_exact": decimal_to_plain_str(std_dec),
            "min_ns": decimal_to_plain_str(min_dec),
            "max_ns": decimal_to_plain_str(max_dec),
            "subtract_mean": subtract_mean,
            "offset_ns": decimal_to_plain_str(offset_dec),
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
            enriched["detrended_ns"] = decimal_to_plain_str(detrended)
            enriched["detrended_float"] = float(detrended)
            result.append(enriched)

        return result


def compute_normalized_channel(
    samples: Sequence[Dict[str, Any]],
    period_ns: int | float | str | Decimal = 1_000_000_000,
    rate_offset_ns_per_period: int | float | str | Decimal = 0,
    auto_fit_rate: bool = False,
) -> Dict[str, Any]:
    """
    Normalizuje pojedynczy kanał (bez odejmowania innego kanału):
    - usuwa wielokrotności okresu nominalnego (domyślnie 1 s = 1_000_000_000 ns, z pełną precyzją Decimal),
    - jest odporny na zgubione impulsy / przerwy USB (rozpoznaje skok o wielokrotność okresu),
    - domyślnie NIE usuwa dryftu zegara (`auto_fit_rate=False`, `rate_offset_ns_per_period=0`),
    - opcjonalnie potrafi dokładnie wyliczyć liniową składową częstotliwościową (`auto_fit_rate=True`,
      metodą najmniejszych kwadratów względem rzeczywistych sekund `elapsed_periods`) albo odjąć
      ręczną korektę `rate_offset_ns_per_period` [ns na okres] bez uśredniania.
    """
    if not samples:
        return {
            "points": [],
            "stats": {
                "count": 0,
                "dropped_pulses": 0,
                "drift_total_ns": None,
                "raw_drift_total_ns": None,
                "span_ns": None,
                "min_ns": None,
                "max_ns": None,
                "mean_ns": None,
                "std_ns": None,
                "applied_rate_ns_per_period": "0",
                "effective_period_ns": str(period_ns),
                "ppm_offset": "0",
                "auto_fit_rate": bool(auto_fit_rate),
            },
        }

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        period = _to_decimal(str(period_ns).strip().replace(" ", "").replace(",", "."))
        if period <= 0:
            period = Decimal("1000000000")

        if rate_offset_ns_per_period in (None, "", 0, "0"):
            manual_rate = Decimal("0")
        else:
            manual_rate = _to_decimal(str(rate_offset_ns_per_period).strip().replace(" ", "").replace(",", "."))

        base = _to_decimal(samples[0]["parsed_value"])
        prev_val = base
        cum_periods = 0
        dropped_pulses = 0

        raw_norm_values: List[Decimal] = []
        elapsed_list: List[int] = []

        for idx, sample in enumerate(samples):
            val = _to_decimal(sample["parsed_value"])
            if idx > 0:
                delta = val - prev_val
                step_p = int((delta / period).to_integral_value(rounding=ROUND_HALF_EVEN))
                if step_p > 1:
                    dropped_pulses += step_p - 1
                cum_periods += step_p
                prev_val = val

            raw_norm = (val - base) - (Decimal(cum_periods) * period)
            raw_norm_values.append(raw_norm)
            elapsed_list.append(cum_periods)

        n = len(raw_norm_values)
        raw_drift_total = raw_norm_values[-1] - raw_norm_values[0]

        applied_rate = Decimal("0")
        intercept = Decimal("0")
        if auto_fit_rate and n >= 2:
            sum_x = Decimal(sum(elapsed_list))
            sum_x2 = Decimal(sum(x * x for x in elapsed_list))
            sum_y = sum(raw_norm_values, Decimal("0"))
            sum_xy = sum((Decimal(x) * y for x, y in zip(elapsed_list, raw_norm_values)), Decimal("0"))
            n_dec = Decimal(n)
            denom = n_dec * sum_x2 - sum_x * sum_x
            if denom != 0:
                applied_rate = (n_dec * sum_xy - sum_x * sum_y) / denom
                intercept = (sum_y - applied_rate * sum_x) / n_dec
        elif manual_rate != 0:
            applied_rate = manual_rate

        norm_values: List[Decimal] = []
        points: List[Dict[str, Any]] = []
        for idx, (sample, raw_norm, x_per) in enumerate(zip(samples, raw_norm_values, elapsed_list)):
            if auto_fit_rate and n >= 2:
                norm_val = raw_norm - (intercept + applied_rate * Decimal(x_per))
            elif applied_rate != 0:
                norm_val = raw_norm - (applied_rate * Decimal(x_per))
            else:
                norm_val = raw_norm
            norm_values.append(norm_val)
            enriched = dict(sample)
            enriched["index"] = idx + 1
            enriched["elapsed_periods"] = x_per
            enriched["value_float"] = float(_to_decimal(sample["parsed_value"]))
            enriched["normalized_ns"] = decimal_to_plain_str(norm_val)
            enriched["normalized_float"] = float(norm_val)
            points.append(enriched)

        mean_dec = sum(norm_values, Decimal("0")) / Decimal(n)
        min_dec = min(norm_values)
        max_dec = max(norm_values)
        span_dec = max_dec - min_dec
        drift_total = norm_values[-1] - norm_values[0]
        effective_period = period + applied_rate
        ppm_offset = (applied_rate / period) * Decimal("1000000") if period > 0 else Decimal("0")

        if n > 1:
            variance = sum(((v - mean_dec) ** 2 for v in norm_values), Decimal("0")) / Decimal(n)
            std_dec = variance.sqrt() if variance > 0 else Decimal("0")
        else:
            std_dec = Decimal("0")

        return {
            "points": points,
            "stats": {
                "count": n,
                "dropped_pulses": dropped_pulses,
                "drift_total_ns": decimal_to_plain_str(drift_total),
                "raw_drift_total_ns": decimal_to_plain_str(raw_drift_total),
                "span_ns": decimal_to_plain_str(span_dec),
                "min_ns": decimal_to_plain_str(min_dec),
                "max_ns": decimal_to_plain_str(max_dec),
                "mean_ns": decimal_to_plain_str(mean_dec),
                "std_ns": round(float(std_dec), 6),
                "std_ns_exact": decimal_to_plain_str(std_dec),
                "applied_rate_ns_per_period": decimal_to_plain_str(applied_rate),
                "effective_period_ns": decimal_to_plain_str(effective_period),
                "ppm_offset": decimal_to_plain_str(ppm_offset),
                "auto_fit_rate": bool(auto_fit_rate),
            },
        }
