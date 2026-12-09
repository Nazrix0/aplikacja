"""
Metryki stabilności czasu i częstotliwości zgodne z ITU-T G.810 / IEEE 1139:
- TIE  (Time Interval Error) [ns] — klasyczne oraz po usunięciu dryftu liniowego
- MTIE (Maximum Time Interval Error) [ns] — estymator O(N) per tau (kolejka monotoniczna)
- TDEV (Time Deviation) [ns] — estymator overlapping O(N) per tau w precyzji Decimal (sumy prefiksowe)
- Maski referencyjne ITU-T: PRC (G.811), PRTC-A (G.8272), PRTC-B (G.8272)
"""

from __future__ import annotations

from collections import deque
import csv
from decimal import Decimal, localcontext
import io
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

from core.parser import DECIMAL_PREC, decimal_to_plain_str, pair_samples_by_time

FAST_NUMPY_THRESHOLD = 500


def _to_decimal(val: Any) -> Decimal:
    return val if isinstance(val, Decimal) else Decimal(str(val))


def estimate_tau0_seconds(samples: Sequence[Dict[str, Any]], default_tau0: float = 1.0) -> float:
    """
    Szacuje nominalny krok próbkowania tau0 [s] na podstawie mediany różnic
    kolejnych znaczników czasu (w ns -> s). Gdy brak danych, zwraca `default_tau0`.
    """
    if len(samples) < 2:
        return default_tau0

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        deltas_s: List[float] = []
        for i in range(1, min(len(samples), 200)):
            prev_ns = _to_decimal(samples[i - 1]["parsed_value"])
            curr_ns = _to_decimal(samples[i]["parsed_value"])
            diff_ns = curr_ns - prev_ns
            if diff_ns > 0:
                deltas_s.append(float(diff_ns / Decimal("1000000000")))

    if not deltas_s:
        return default_tau0

    deltas_s.sort()
    median = deltas_s[len(deltas_s) // 2]
    # Jeśli bardzo blisko typowych okresów (1s, 0.1s, 0.01s, 10s), zaokrąglij czysto
    for canonical in (0.001, 0.01, 0.1, 0.5, 1.0, 2.0, 5.0, 10.0):
        if abs(median - canonical) / canonical < 0.05:
            return canonical
    return round(median, 6) if median > 0 else default_tau0


def extract_phase_series_ns(
    samples_a: Sequence[Dict[str, Any]],
    samples_b: Optional[Sequence[Dict[str, Any]]] = None,
    tau0_s: float = 1.0,
) -> Tuple[List[Decimal], List[Optional[str]], Dict[str, Any]]:
    """
    Buduje serię błędu czasowego x_i [ns] w pełnej precyzji Decimal (35 cyfr):
    - tryb pary (`samples_b` podane): paruje impulsy po czasie (odporne na zgubiony impuls / przesunięcie startu)
    - tryb pojedynczego kanału (`samples_b` is None): x_i = A_i - (A_0 + i * tau0_ns)
    """
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        if samples_b is not None:
            max_diff_ns = Decimal(str(tau0_s)) * Decimal("1000000000") * Decimal("0.55")
            paired, pair_stats = pair_samples_by_time(samples_a, samples_b, max_diff_ns=max_diff_ns)
            phase = [diff for _, _, diff in paired]
            timestamps = [sa.get("timestamp") or sb.get("timestamp") for sa, sb, _ in paired]
            return phase, timestamps, pair_stats

        if not samples_a:
            return [], [], {"matched": 0, "unmatched_a": 0, "unmatched_b": 0, "tolerance_ns": None}

        period_ns = Decimal(str(tau0_s)) * Decimal("1000000000")
        base = _to_decimal(samples_a[0]["parsed_value"])
        phase = [
            _to_decimal(samples_a[i]["parsed_value"]) - (base + Decimal(i) * period_ns)
            for i in range(len(samples_a))
        ]
        timestamps = [s.get("timestamp") for s in samples_a]
        return phase, timestamps, {"matched": len(samples_a), "unmatched_a": 0, "unmatched_b": 0, "tolerance_ns": None}


def _remove_linear_drift(values: Sequence[Decimal]) -> Tuple[List[Decimal], Decimal]:
    """Usuwa liniowy trend (dryft częstotliwości metodą najmniejszych kwadratów) w Decimal."""
    n = len(values)
    if n < 2:
        return list(values), Decimal("0")

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        n_dec = Decimal(n)
        sum_x = Decimal(n * (n - 1)) / Decimal(2)
        sum_x2 = Decimal((n - 1) * n * (2 * n - 1)) / Decimal(6)
        sum_y = sum(values, Decimal("0"))
        sum_xy = sum((Decimal(i) * y for i, y in enumerate(values)), Decimal("0"))

        denom = n_dec * sum_x2 - sum_x * sum_x
        if denom == 0:
            return list(values), Decimal("0")

        slope = (n_dec * sum_xy - sum_x * sum_y) / denom
        intercept = (sum_y - slope * sum_x) / n_dec
        residuals = [y - (intercept + slope * Decimal(i)) for i, y in enumerate(values)]
        return residuals, slope


def compute_tie(
    phase_ns: Sequence[Decimal],
    timestamps: Sequence[Optional[str]],
    tau0_s: float = 1.0,
    remove_drift: bool = False,
) -> Dict[str, Any]:
    """
    Oblicza TIE(t) = x(t) - x(t0) w nanosekundach (opcjonalnie z usunięciem dryftu liniowego).
    """
    n = len(phase_ns)
    if n == 0:
        return {
            "points": [],
            "count": 0,
            "peak_to_peak_ns": None,
            "rms_ns": None,
            "slope_ns_per_s": None,
            "remove_drift": remove_drift,
        }

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        x0 = phase_ns[0]
        tie_vals = [x - x0 for x in phase_ns]

        slope_ns_per_sample = Decimal("0")
        if remove_drift and n >= 2:
            tie_vals, slope_ns_per_sample = _remove_linear_drift(tie_vals)

        min_v = min(tie_vals)
        max_v = max(tie_vals)
        ptp = max_v - min_v
        mean_sq = sum((v * v for v in tie_vals), Decimal("0")) / Decimal(n)
        rms = mean_sq.sqrt() if mean_sq > 0 else Decimal("0")
        slope_per_s = (
            slope_ns_per_sample / Decimal(str(tau0_s))
            if remove_drift and tau0_s > 0
            else Decimal("0")
        )

        points = []
        for i, v in enumerate(tie_vals):
            points.append(
                {
                    "index": i + 1,
                    "t_s": round(i * tau0_s, 6),
                    "timestamp": timestamps[i] if i < len(timestamps) else None,
                    "tie_ns": decimal_to_plain_str(v),
                    "value_ns": float(v),
                }
            )

        return {
            "points": points,
            "count": n,
            "peak_to_peak_ns": decimal_to_plain_str(ptp),
            "peak_to_peak_float": float(ptp),
            "rms_ns": decimal_to_plain_str(rms),
            "rms_float": float(rms),
            "slope_ns_per_s": decimal_to_plain_str(slope_per_s) if remove_drift else None,
            "remove_drift": remove_drift,
        }


def build_tau_multipliers(max_m: int, grid: str = "log") -> List[int]:
    """
    Generuje posortowaną listę całkowitych mnożników n (dla tau = n * tau0):
    - 'octave': potęgi dwójki (1, 2, 4, 8, ...)
    - 'decade': 1, 2, 5 na dekadę (1, 2, 5, 10, 20, 50, ...)
    - 'log':    gęsta siatka logarytmiczna (~12 punktów/dekadę + końcowe max_m)
    """
    if max_m < 1:
        return []

    if grid == "octave":
        res = []
        m = 1
        while m <= max_m:
            res.append(m)
            m *= 2
        if res[-1] != max_m:
            res.append(max_m)
        return res

    if grid == "decade":
        res = []
        exp = 0
        while True:
            base = 10 ** exp
            added = False
            for k in (1, 2, 5):
                m = k * base
                if m <= max_m:
                    res.append(m)
                    added = True
            if not added or base * 10 > max_m * 10:
                break
            exp += 1
        if res and res[-1] != max_m:
            res.append(max_m)
        return sorted(set(res))

    # Domyślnie gęsta siatka logarytmiczna (ok. 12 pkt/dekadę)
    if max_m <= 25:
        return list(range(1, max_m + 1))

    pts = set(range(1, min(11, max_m + 1)))
    log_max = math.log10(max_m)
    steps = max(20, int(log_max * 14))
    for i in range(steps + 1):
        val = int(round(10 ** (i * log_max / steps)))
        if 1 <= val <= max_m:
            pts.add(val)
    pts.add(max_m)
    return sorted(pts)


def _sliding_mtie_for_m(values: Sequence[Decimal], m: int) -> Decimal:
    """
    Oblicza MTIE(m * tau0) = max_k (max(x[k..k+m]) - min(x[k..k+m]))
    w złożoności O(N) za pomocą dwóch kolejek monotonicznych (okno długości m+1).
    """
    window_len = m + 1
    max_q: deque[int] = deque()
    min_q: deque[int] = deque()
    best = Decimal("0")

    for i, val in enumerate(values):
        while max_q and values[max_q[-1]] <= val:
            max_q.pop()
        max_q.append(i)
        if max_q[0] <= i - window_len:
            max_q.popleft()

        while min_q and values[min_q[-1]] >= val:
            min_q.pop()
        min_q.append(i)
        if min_q[0] <= i - window_len:
            min_q.popleft()

        if i >= m:
            span = values[max_q[0]] - values[min_q[0]]
            if span > best:
                best = span

    return best


def _sliding_mtie_float_for_m(values: Sequence[float], m: int) -> float:
    """Szybki wariant O(N) kolejki monotonicznej dla dużych serii (>500 próbek) już po odjęciu x0 w Decimal."""
    window_len = m + 1
    max_q: deque[int] = deque()
    min_q: deque[int] = deque()
    best = 0.0

    for i, val in enumerate(values):
        while max_q and values[max_q[-1]] <= val:
            max_q.pop()
        max_q.append(i)
        if max_q[0] <= i - window_len:
            max_q.popleft()

        while min_q and values[min_q[-1]] >= val:
            min_q.pop()
        min_q.append(i)
        if min_q[0] <= i - window_len:
            min_q.popleft()

        if i >= m:
            span = values[max_q[0]] - values[min_q[0]]
            if span > best:
                best = span

    return best


def compute_mtie(
    phase_ns: Sequence[Decimal],
    tau0_s: float = 1.0,
    grid: str = "log",
) -> List[Dict[str, Any]]:
    """Oblicza krzywą MTIE(tau) [ns] dla tau = n * tau0 (wymaga N >= 2)."""
    n = len(phase_ns)
    if n < 2:
        return []

    multipliers = build_tau_multipliers(n - 1, grid=grid)
    results: List[Dict[str, Any]] = []

    if n > FAST_NUMPY_THRESHOLD:
        with localcontext() as ctx:
            ctx.prec = DECIMAL_PREC
            x0 = phase_ns[0]
            shifted = [float(v - x0) for v in phase_ns]
        for m in multipliers:
            val_f = _sliding_mtie_float_for_m(shifted, m)
            results.append(
                {
                    "n": m,
                    "tau_s": round(m * tau0_s, 9),
                    "mtie_ns": decimal_to_plain_str(Decimal(f"{val_f:.9f}")),
                    "value_ns": val_f,
                }
            )
        return results

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        for m in multipliers:
            val = _sliding_mtie_for_m(phase_ns, m)
            results.append(
                {
                    "n": m,
                    "tau_s": round(m * tau0_s, 9),
                    "mtie_ns": decimal_to_plain_str(val),
                    "value_ns": float(val),
                }
            )
    return results


def compute_tdev(
    phase_ns: Sequence[Decimal],
    tau0_s: float = 1.0,
    grid: str = "log",
) -> List[Dict[str, Any]]:
    """
    Oblicza overlapping TDEV(tau) [ns] zgodnie z ITU-T G.810 / IEEE 1139.
    Dla krótkich serii (<=500) liczy całkowicie w 35-cyfrowym Decimal;
    dla długich serii (>500, np. 24h = 86 400 próbek) używa wektorowych sum prefiksowych NumPy
    na wartościach przesuniętych o x0 w Decimal (precyzja pod-femtosekundowa i czas < 0,1 s).
    """
    n_samples = len(phase_ns)
    max_m = (n_samples - 1) // 3
    if max_m < 1:
        return []

    multipliers = build_tau_multipliers(max_m, grid=grid)
    results: List[Dict[str, Any]] = []

    if n_samples > FAST_NUMPY_THRESHOLD and np is not None:
        with localcontext() as ctx:
            ctx.prec = DECIMAL_PREC
            x0 = phase_ns[0]
            shifted = np.fromiter((float(v - x0) for v in phase_ns), dtype=np.float64, count=n_samples)

        prefix = np.empty(n_samples + 1, dtype=np.float64)
        prefix[0] = 0.0
        np.cumsum(shifted, out=prefix[1:])

        for m in multipliers:
            terms = n_samples - 3 * m + 1
            if terms <= 0:
                continue
            inner = (
                prefix[3 * m : 3 * m + terms]
                - 3.0 * prefix[2 * m : 2 * m + terms]
                + 3.0 * prefix[m : m + terms]
                - prefix[:terms]
            )
            var = float(np.dot(inner, inner)) / (6.0 * (m * m) * terms)
            tdev_f = math.sqrt(var) if var > 0.0 else 0.0
            results.append(
                {
                    "n": m,
                    "tau_s": round(m * tau0_s, 9),
                    "tdev_ns": decimal_to_plain_str(Decimal(f"{tdev_f:.9f}")),
                    "value_ns": tdev_f,
                }
            )
        return results

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        x0 = phase_ns[0]
        prefix_dec: List[Decimal] = [Decimal("0")] * (n_samples + 1)
        acc = Decimal("0")
        for idx, val in enumerate(phase_ns):
            acc += val - x0
            prefix_dec[idx + 1] = acc

        three = Decimal(3)
        six = Decimal(6)

        for m in multipliers:
            terms = n_samples - 3 * m + 1
            if terms <= 0:
                continue
            sum_sq = Decimal("0")
            m2 = 2 * m
            m3 = 3 * m
            for j in range(terms):
                inner = prefix_dec[j + m3] - three * prefix_dec[j + m2] + three * prefix_dec[j + m] - prefix_dec[j]
                sum_sq += inner * inner

            denom = six * Decimal(m * m) * Decimal(terms)
            var = sum_sq / denom
            tdev_val = var.sqrt() if var > 0 else Decimal("0")
            results.append(
                {
                    "n": m,
                    "tau_s": round(m * tau0_s, 9),
                    "tdev_ns": decimal_to_plain_str(tdev_val),
                    "value_ns": float(tdev_val),
                }
            )
    return results


def get_itu_mask(metric: str, mask_name: str, taus_s: Sequence[float]) -> Optional[Dict[str, Any]]:
    """
    Zwraca punkty referencyjnej maski normy ITU-T (w ns) dla wybranych wartości tau [s]:
    - 'prc'    : ITU-T G.811 (Primary Reference Clock)
    - 'prtc_a' : ITU-T G.8272 PRTC-A
    - 'prtc_b' : ITU-T G.8272 PRTC-B
    """
    mask_key = (mask_name or "none").lower()
    if mask_key in ("", "none") or not taus_s:
        return None

    labels = {
        "prc": "Maska ITU-T G.811 (PRC)",
        "prtc_a": "Maska ITU-T G.8272 (PRTC-A)",
        "prtc_b": "Maska ITU-T G.8272 (PRTC-B)",
    }
    if mask_key not in labels:
        return None

    points: List[Dict[str, float]] = []
    for tau in taus_s:
        if tau <= 0:
            continue
        limit_ns: Optional[float] = None
        if metric == "mtie":
            if mask_key == "prc":
                # G.811 MTIE: 275 ns dla 0.1..1000s, 1e-2*tau + 265 dla tau > 1000s (uproszczone ns)
                limit_ns = 275.0 if tau <= 1000.0 else (0.01 * tau + 265.0)
            elif mask_key == "prtc_a":
                # G.8272 PRTC-A MTIE: 0.275*tau + 25 ns (tau <= 273s), 100 ns (tau > 273s)
                limit_ns = min(100.0, 0.275 * tau + 25.0)
            elif mask_key == "prtc_b":
                # G.8272 PRTC-B MTIE: 0.275*tau + 25 ns (tau <= 54.5s), 40 ns (tau > 54.5s)
                limit_ns = min(40.0, 0.275 * tau + 25.0)
        elif metric == "tdev":
            if mask_key == "prc":
                # G.811 TDEV: 3 ns (tau <= 100s), 0.03*tau (100..1000s), 30 ns (tau > 1000s)
                if tau <= 100.0:
                    limit_ns = 3.0
                elif tau <= 1000.0:
                    limit_ns = 0.03 * tau
                else:
                    limit_ns = 30.0
            elif mask_key == "prtc_a":
                # G.8272 PRTC-A TDEV: 3 ns (tau <= 100s), 0.03*tau (100..1000s), 30 ns (>1000s)
                if tau <= 100.0:
                    limit_ns = 3.0
                elif tau <= 1000.0:
                    limit_ns = 0.03 * tau
                else:
                    limit_ns = 30.0
            elif mask_key == "prtc_b":
                # G.8272 PRTC-B TDEV: 1 ns (tau <= 100s), 0.01*tau (100..1000s), 10 ns (>1000s)
                if tau <= 100.0:
                    limit_ns = 1.0
                elif tau <= 1000.0:
                    limit_ns = 0.01 * tau
                else:
                    limit_ns = 10.0

        if limit_ns is not None:
            points.append({"tau_s": tau, "limit_ns": round(limit_ns, 6)})

    return {"name": mask_key, "label": labels[mask_key], "points": points}


def compute_stability_bundle(
    samples_a: Sequence[Dict[str, Any]],
    samples_b: Optional[Sequence[Dict[str, Any]]] = None,
    tau0: Optional[float] = None,
    remove_drift: bool = False,
    grid: str = "log",
    mask_name: str = "none",
) -> Dict[str, Any]:
    """Zwraca kompletny pakiet analizy metrologicznej: TIE, MTIE, TDEV oraz opcjonalne maski ITU-T."""
    resolved_tau0 = float(tau0) if (tau0 is not None and tau0 > 0) else estimate_tau0_seconds(samples_a)
    phase_ns, timestamps, pairing = extract_phase_series_ns(samples_a, samples_b, tau0_s=resolved_tau0)

    tie = compute_tie(phase_ns, timestamps, tau0_s=resolved_tau0, remove_drift=remove_drift)
    analysis_phase = phase_ns
    if remove_drift and len(phase_ns) >= 2:
        analysis_phase, _ = _remove_linear_drift(phase_ns)

    mtie = compute_mtie(analysis_phase, tau0_s=resolved_tau0, grid=grid)
    tdev = compute_tdev(analysis_phase, tau0_s=resolved_tau0, grid=grid)

    mtie_mask = get_itu_mask("mtie", mask_name, [p["tau_s"] for p in mtie])
    tdev_mask = get_itu_mask("tdev", mask_name, [p["tau_s"] for p in tdev])

    return {
        "unit": "ns",
        "tau0_s": resolved_tau0,
        "sample_count": len(phase_ns),
        "pairing": pairing,
        "remove_drift": remove_drift,
        "grid": grid,
        "tie": tie,
        "mtie": mtie,
        "tdev": tdev,
        "masks": {
            "mtie": mtie_mask,
            "tdev": tdev_mask,
        },
    }


def export_stability_csv(bundle: Dict[str, Any], section: str = "mtie_tdev") -> str:
    """Eksportuje wyniki TIE albo MTIE/TDEV do pliku CSV (z zachowaniem pełnej precyzji Decimal)."""
    buf = io.StringIO()
    writer = csv.writer(buf)

    if section == "tie":
        writer.writerow(["index", "t_s", "timestamp_utc", "tie_ns"])
        for pt in bundle["tie"]["points"]:
            writer.writerow([pt["index"], pt["t_s"], pt.get("timestamp") or "", pt["tie_ns"]])
        return buf.getvalue()

    tdev_by_n = {p["n"]: p["tdev_ns"] for p in bundle["tdev"]}
    writer.writerow(["n", "tau_s", "mtie_ns", "tdev_ns"])
    for pt in bundle["mtie"]:
        writer.writerow([pt["n"], pt["tau_s"], pt["mtie_ns"], tdev_by_n.get(pt["n"], "")])
    return buf.getvalue()
