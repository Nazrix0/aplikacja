"""Testy parsera ramek HEX TIA-V110, precyzji Decimal, overflow i obliczeń różnic/detrendingu."""

from decimal import Decimal, localcontext

from core.parser import (
    CLOCK_FACTOR,
    DECIMAL_PREC,
    MAX_TS_CNT,
    compute_detrended,
    compute_normalized_channel,
    compute_pair_differences,
    compute_timestamp_ns,
    decimal_to_plain_str,
    parse_raw_data,
    parse_raw_frames,
)


def test_parse_raw_frames_valid_and_noisy():
    raw = (
        "szum_przed\n"
        "01 00000005 000000000064 2000\r\n"
        "uszkodzona linia XYZ\n"
        "02 00000006 0000000000C8 0000\n"
    )
    frames = parse_raw_frames(raw)
    assert len(frames) == 2

    assert frames[0].channel == 1
    assert frames[0].event_cnt == 5
    assert frames[0].ts_cnt == 0x64
    assert frames[0].ts_fine == 0x2000

    assert frames[1].channel == 2
    assert frames[1].event_cnt == 6
    assert frames[1].ts_cnt == 0xC8
    assert frames[1].ts_fine == 0


def test_compute_timestamp_ns_decimal_precision():
    # ts_cnt=100, ts_fine=8192 (=0.5 taktu) => 100.5 * (1 / 0.55) ns w 35-cyfrowym kontekście
    val = compute_timestamp_ns(100, 8192, overflow_count=0)
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        expected = Decimal("100.5") * CLOCK_FACTOR
    assert val == expected
    assert isinstance(val, Decimal)


def test_parse_raw_data_detects_42bit_overflow():
    last_ts = {}
    overflows = {}

    frame1 = f"01 00000001 {MAX_TS_CNT - 5:012X} 0000"
    frame2 = "01 00000002 00000000000A 0000"

    res1 = parse_raw_data(frame1, last_ts, overflows)
    res2 = parse_raw_data(frame2, last_ts, overflows)

    assert res1[0].overflow_count == 0
    assert res2[0].overflow_count == 1
    assert res2[0].parsed_value_ns > res1[0].parsed_value_ns


def test_compute_pair_differences_and_subtract_mean():
    samples_a = [
        {"parsed_value": "1000000010.0", "timestamp": "2026-01-01T00:00:01Z"},
        {"parsed_value": "2000000012.0", "timestamp": "2026-01-01T00:00:02Z"},
        {"parsed_value": "3000000014.0", "timestamp": "2026-01-01T00:00:03Z"},
    ]
    samples_b = [
        {"parsed_value": "1000000000.0", "timestamp": "2026-01-01T00:00:01Z"},
        {"parsed_value": "2000000000.0", "timestamp": "2026-01-01T00:00:02Z"},
        {"parsed_value": "3000000000.0", "timestamp": "2026-01-01T00:00:03Z"},
    ]

    res = compute_pair_differences(samples_a, samples_b, subtract_mean=False)
    assert res["count"] == 3
    assert Decimal(res["mean_ns"]) == Decimal("12.0")
    assert [p["plot_value_ns"] for p in res["points"]] == [10.0, 12.0, 14.0]

    res_centered = compute_pair_differences(samples_a, samples_b, subtract_mean=True)
    assert [p["plot_value_ns"] for p in res_centered["points"]] == [-2.0, 0.0, 2.0]
    assert [p["display_diff_ns"] for p in res_centered["points"]] == ["-2", "0", "2"]
    assert [p["diff_ns"] for p in res_centered["points"]] == ["10", "12", "14"]


def test_compute_detrended_removes_1pps_ramp():
    samples = [
        {"parsed_value": "500.0"},
        {"parsed_value": "1000000501.5"},
        {"parsed_value": "2000000499.0"},
    ]
    det = compute_detrended(samples, period_ns=1_000_000_000)
    assert [d["detrended_float"] for d in det] == [0.0, 1.5, -1.0]


def test_pair_differences_survives_missing_pulse_and_startup_offset():
    # CH1 złapał dodatkowy impuls na starcie (0s) ORAZ zgubił impuls w 3. sekundzie!
    samples_a = [
        {"parsed_value": "10.0"},             # sierota na starcie (0s)
        {"parsed_value": "1000000010.0"},     # 1s -> diff 10 ns
        {"parsed_value": "2000000011.0"},     # 2s -> diff 11 ns
        # brak 3s!
        {"parsed_value": "4000000013.0"},     # 4s -> diff 13 ns
        {"parsed_value": "5000000014.0"},     # 5s -> diff 14 ns
    ]
    samples_b = [
        {"parsed_value": "1000000000.0"},     # 1s
        {"parsed_value": "2000000000.0"},     # 2s
        {"parsed_value": "3000000000.0"},     # 3s (niesparowany — brak na CH1)
        {"parsed_value": "4000000000.0"},     # 4s
        {"parsed_value": "5000000000.0"},     # 5s
    ]

    res = compute_pair_differences(samples_a, samples_b)
    assert res["count"] == 4
    assert res["unmatched_a"] == 1
    assert res["unmatched_b"] == 1
    assert [p["plot_value_ns"] for p in res["points"]] == [10.0, 11.0, 13.0, 14.0]
    assert Decimal(res["mean_ns"]) == Decimal("12.0")


def test_decimal_to_plain_str_never_uses_scientific_notation():
    assert decimal_to_plain_str(Decimal("1.23E-7")) == "0.000000123"
    assert decimal_to_plain_str(Decimal("-5.500E-8")) == "-0.000000055"
    assert decimal_to_plain_str(Decimal("0E-34")) == "0"
    assert decimal_to_plain_str(Decimal("1000000000.000000")) == "1000000000"


def test_pair_differences_handles_490ms_constant_phase_offset():
    # Dwa niezsynchronizowane sygnały 1 PPS przesunięte o 490 ms (0.49 s) muszą się poprawnie sparować
    samples_a = [{"parsed_value": str(Decimal(i) * Decimal("1000000000") + Decimal("490000000.25"))} for i in range(1, 6)]
    samples_b = [{"parsed_value": str(Decimal(i) * Decimal("1000000000"))} for i in range(1, 6)]

    res = compute_pair_differences(samples_a, samples_b)
    assert res["count"] == 5
    assert res["unmatched_a"] == 0
    assert res["unmatched_b"] == 0
    assert res["mean_ns"] == "490000000.25"


def test_compute_normalized_channel_removes_seconds_keeps_drift_and_survives_drops():
    # Sygnał 1 PPS z dryftem +10 ns/s oraz zgubionym impulsem w 3. sekundzie (przeskok 2s -> 4s)
    samples = [
        {"parsed_value": "5000000.0"},             # t=0s  -> norm = 0 ns
        {"parsed_value": "1005000010.0"},          # t=1s  -> norm = +10 ns
        {"parsed_value": "2005000020.0"},          # t=2s  -> norm = +20 ns
        # brak t=3s (zgubiony impuls!)
        {"parsed_value": "4005000040.0"},          # t=4s  -> norm = +40 ns (bez skoku o 1 s!)
        {"parsed_value": "5005000050.5"},          # t=5s  -> norm = +50.5 ns
    ]

    res = compute_normalized_channel(samples, period_ns=1_000_000_000)
    pts = res["points"]
    st = res["stats"]

    assert [p["normalized_float"] for p in pts] == [0.0, 10.0, 20.0, 40.0, 50.5]
    assert [p["elapsed_periods"] for p in pts] == [0, 1, 2, 4, 5]
    assert st["count"] == 5
    assert st["dropped_pulses"] == 1
    assert st["drift_total_ns"] == "50.5"
    assert st["span_ns"] == "50.5"


def test_compute_normalized_channel_sub_ns_period_and_auto_fit_rate():
    # Sygnał 1 PPS z dokładnym dryftem zegara +63.9796 ns/s oraz zgubionym impulsem (t=2s -> t=4s)
    slope = Decimal("63.9796")
    times = [0, 1, 2, 4, 5, 6]
    samples = [
        {"parsed_value": str(Decimal("5000000") + Decimal(t) * (Decimal("1000000000") + slope))}
        for t in times
    ]

    # 1. Auto-wyliczanie składowej metodą najmniejszych kwadratów (odporne na brak t=3s!)
    res_auto = compute_normalized_channel(samples, period_ns="1000000000", auto_fit_rate=True)
    assert Decimal(res_auto["stats"]["applied_rate_ns_per_period"]) == slope
    assert Decimal(res_auto["stats"]["effective_period_ns"]) == Decimal("1000000063.9796")
    assert all(abs(p["normalized_float"]) < 1e-9 for p in res_auto["points"])

    # 2. Sub-nanosekundowy period_ns bezpośrednio bez zaokrąglania do int
    res_sub = compute_normalized_channel(samples, period_ns="1000000063.9796")
    assert all(abs(p["normalized_float"]) < 1e-9 for p in res_sub["points"])

    # 3. Ręczna korekta rate_offset_ns_per_period
    res_rate = compute_normalized_channel(samples, period_ns="1000000000", rate_offset_ns_per_period="63.9796")
    assert all(abs(p["normalized_float"]) < 1e-9 for p in res_rate["points"])
