"""Testy precyzji wielowątkowej/wielodobowej Decimal, metryk TIE/MTIE/TDEV oraz filtrów Archiwum."""

from __future__ import annotations

import base64
from decimal import Decimal, localcontext
import threading
import time

from api.app import create_app
from core.config import ConfigManager
from core.controller import TDCController
from core.metrics import (
    compute_mtie,
    compute_stability_bundle,
    compute_tdev,
    compute_tie,
    estimate_tau0_seconds,
    get_itu_mask,
)
from core.parser import (
    CLOCK_FACTOR,
    DECIMAL_PREC,
    FINE_DIVISOR,
    compute_pair_differences,
    compute_timestamp_ns,
)
from core.simulator import MockTDCDevice
from core.storage import MeasurementStorage


def test_decimal_precision_identical_in_background_thread():
    main_val = compute_timestamp_ns(0x123456789AB, 12345, overflow_count=5)
    thread_result = []

    def worker():
        thread_result.append(compute_timestamp_ns(0x123456789AB, 12345, overflow_count=5))

    t = threading.Thread(target=worker)
    t.start()
    t.join()

    assert len(thread_result) == 1
    assert thread_result[0] == main_val
    assert len(str(main_val).replace(".", "")) >= 34


def test_ten_day_timestamp_subpicosecond_difference_beats_float64():
    """Po 10 dniach pracy 64-bit float traci 1 fine tick (~0.111 ps), a Decimal zachowuje go dokładnie."""
    # ~10 dni w przepełnieniach licznika (110 * ~8000 s ≈ 880 000 s ≈ 10.2 dnia)
    val_a = compute_timestamp_ns(123456, 1, overflow_count=110)
    val_b = compute_timestamp_ns(123456, 0, overflow_count=110)

    # Udowodnij, że zwykły 64-bit float całkowicie gubi tę różnicę!
    assert float(val_a) - float(val_b) == 0.0

    # Nasz parser w Decimal musi odzyskać dokładną wartość 1 fine ticka (~0.000110973 ns)
    diff_res = compute_pair_differences(
        [{"parsed_value": str(val_a)}],
        [{"parsed_value": str(val_b)}],
    )
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        expected_tick_ns = (Decimal(1) / FINE_DIVISOR) * CLOCK_FACTOR
        recovered = Decimal(diff_res["points"][0]["diff_ns"])
        assert abs(recovered - expected_tick_ns) < Decimal("1e-18")


def test_tie_mtie_tdev_match_reference_definitions():
    # Sekwencja z szumem + dryftem liniowym (16 próbek, tau0 = 1s)
    raw_phase = [
        Decimal(x)
        for x in [
            "10.0", "11.2", "11.8", "13.5", "14.1", "15.9", "16.0", "17.4",
            "18.1", "18.9", "20.2", "21.0", "21.6", "23.3", "24.0", "25.1",
        ]
    ]
    timestamps = [f"2026-12-07T10:00:{i:02d}Z" for i in range(len(raw_phase))]

    # 1. TIE bez i z usuwaniem dryftu
    tie = compute_tie(raw_phase, timestamps, tau0_s=1.0, remove_drift=False)
    assert tie["count"] == 16
    assert Decimal(tie["points"][0]["tie_ns"]) == Decimal("0")
    assert Decimal(tie["peak_to_peak_ns"]) == Decimal("15.1")

    tie_nodrift = compute_tie(raw_phase, timestamps, tau0_s=1.0, remove_drift=True)
    assert Decimal(tie_nodrift["peak_to_peak_ns"]) < Decimal("2.0")
    assert Decimal(tie_nodrift["slope_ns_per_s"]) > Decimal("0.9")

    # 2. MTIE O(N) vs bezpośrednia definicja referencyjna O(N*m)
    mtie_list = compute_mtie(raw_phase, tau0_s=1.0, grid="log")
    assert len(mtie_list) > 0
    for item in mtie_list:
        m = item["n"]
        brute = max(
            max(raw_phase[k : k + m + 1]) - min(raw_phase[k : k + m + 1])
            for k in range(len(raw_phase) - m)
        )
        assert Decimal(item["mtie_ns"]) == brute

    # 3. TDEV O(N) vs bezpośrednia definicja ITU-T G.810 (podwójna suma)
    tdev_list = compute_tdev(raw_phase, tau0_s=1.0, grid="log")
    assert len(tdev_list) == 5  # (16 - 1) // 3 = 5
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        for item in tdev_list:
            m = item["n"]
            n_terms = len(raw_phase) - 3 * m + 1
            outer = Decimal("0")
            for j in range(n_terms):
                inner = sum(
                    (raw_phase[i + 2 * m] - 2 * raw_phase[i + m] + raw_phase[i] for i in range(j, j + m)),
                    Decimal("0"),
                )
                outer += inner * inner
            expected_tdev = (outer / (Decimal(6) * Decimal(m * m) * Decimal(n_terms))).sqrt()
            assert abs(Decimal(item["tdev_ns"]) - expected_tdev) < Decimal("1e-25")


def test_tdev_of_pure_linear_drift_is_zero():
    # Czysty dryft liniowy ma zerowe drugie różnice => TDEV == 0
    linear = [Decimal(100) + Decimal("2.5") * Decimal(i) for i in range(20)]
    tdev = compute_tdev(linear, tau0_s=1.0, grid="octave")
    assert len(tdev) >= 3
    for pt in tdev:
        assert Decimal(pt["tdev_ns"]) == Decimal("0")


def test_tau0_auto_estimation_and_itu_masks():
    samples = [{"parsed_value": str(Decimal(i) * Decimal("1000000000") + Decimal("0.2"))} for i in range(1, 10)]
    assert estimate_tau0_seconds(samples) == 1.0

    for mask_name in ("prc", "prtc_a", "prtc_b"):
        m_mtie = get_itu_mask("mtie", mask_name, [1.0, 10.0, 100.0, 2000.0])
        m_tdev = get_itu_mask("tdev", mask_name, [1.0, 10.0, 100.0, 2000.0])
        assert m_mtie is not None and len(m_mtie["points"]) == 4
        assert m_tdev is not None and len(m_tdev["points"]) == 4


def test_stability_bundle_handles_dropped_pulse_without_1s_spike():
    # 10 sekund 1 PPS, ale CH1 gubi 5. impuls -> MTIE musi pozostać rzędu pojedynczych ns, nie 1e9 ns!
    samples_a = [
        {"parsed_value": str(Decimal(i) * Decimal("1000000000") + Decimal("12.0") + Decimal("0.2") * Decimal(i % 3))}
        for i in range(1, 11)
        if i != 5
    ]
    samples_b = [
        {"parsed_value": str(Decimal(i) * Decimal("1000000000"))}
        for i in range(1, 11)
    ]

    bundle = compute_stability_bundle(samples_a, samples_b, tau0=1.0)
    assert bundle["sample_count"] == 9
    assert bundle["pairing"]["unmatched_b"] == 1
    assert bundle["pairing"]["unmatched_a"] == 0
    assert max(p["value_ns"] for p in bundle["mtie"]) < 1.0
    assert len(bundle["tdev"]) >= 2
    assert max(p["value_ns"] for p in bundle["tdev"]) < 1.0


def test_large_dataset_mtie_and_tdev_numpy_fast_and_accurate():
    """Sprawdza szybką ścieżkę NumPy (>500 próbek): 10 000 próbek musi liczyć się poniżej 2 s i dokładnie."""
    n = 10_000
    # Czysty dryft 0.01 ns/s + mała oscylacja ±0.5 ns
    phase = [Decimal("1000000") + Decimal("0.01") * Decimal(i) + (Decimal("0.5") if i % 2 == 0 else Decimal("-0.5")) for i in range(n)]

    t0 = time.monotonic()
    mtie = compute_mtie(phase, tau0_s=1.0, grid="log")
    tdev = compute_tdev(phase, tau0_s=1.0, grid="log")
    elapsed = time.monotonic() - t0

    assert elapsed < 2.0, f"Obliczenia dla 10 000 próbek trwały zbyt długo: {elapsed:.2f}s"
    assert len(mtie) > 20
    assert len(tdev) > 15
    # Całkowita rozpiętość dla n=9999 to ~0.01*9999 + 1.0 = ~100.99 ns
    assert abs(mtie[-1]["value_ns"] - 100.99) < 0.05
    # TDEV dla małej oscylacji ±0.5 ns musi być rzędu ~0.5 ns (i spadać z tau)
    assert tdev[0]["value_ns"] > tdev[-1]["value_ns"]


def _basic_header(user: str, password: str) -> dict:
    raw = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {raw}"}


def test_api_archive_filters_txt_files_and_stability_endpoints(tmp_path):
    cfg_mgr = ConfigManager(
        path=str(tmp_path / "config.json"),
        initial_data={
            "device": {"mode": "mock"},
            "measurement": {"active_channels": [1, 2], "read_interval": 0.01},
            "storage": {"output_dir": str(tmp_path / "wyniki")},
        },
    )
    storage = MeasurementStorage(output_dir=str(tmp_path / "wyniki"), save_txt_files=True)
    mock_dev = MockTDCDevice(active_channels=[1, 2], pulse_interval_s=0.01, seed=55)
    ctrl = TDCController(cfg_mgr, storage, device=mock_dev, auto_connect=True)
    app = create_app(ctrl, storage, secret_key="metrics-test-secret")
    app.config["TESTING"] = True

    client = app.test_client()
    h1 = _basic_header("operator1", "tdc-password-1")
    h2 = _basic_header("operator2", "tdc-password-2")

    try:
        # Sesja 1 (operator1, kanały 1,2, min. 12 próbek -> min. 6 par dla MTIE/TDEV)
        r1 = client.post("/api/device/measurement/start", json={"limit": 16, "name": "alpha_1pps"}, headers=h1)
        assert r1.status_code == 200
        s1_id = r1.get_json()["session"]["id"]

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and ctrl.get_status()["is_measuring"]:
            time.sleep(0.02)

        # Sesja 2 (operator2, tylko kanał 1)
        assert client.put("/api/device/config", json={"active_channels": [1]}, headers=h2).status_code == 200
        r2 = client.post("/api/device/measurement/start", json={"limit": 6, "name": "beta_ch1"}, headers=h2)
        assert r2.status_code == 200
        s2_id = r2.get_json()["session"]["id"]

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and ctrl.get_status()["is_measuring"]:
            time.sleep(0.02)

        # Filtry Archiwum
        assert len(client.get("/api/sessions?username=operator1", headers=h1).get_json()["sessions"]) == 1
        assert len(client.get("/api/sessions?search=beta", headers=h1).get_json()["sessions"]) == 1
        assert len(client.get("/api/sessions?channel=2", headers=h1).get_json()["sessions"]) == 1
        assert len(client.get("/api/sessions?status=completed", headers=h1).get_json()["sessions"]) == 2
        assert "operator1" in client.get("/api/users", headers=h1).get_json()["users"]

        # Lista i pobieranie plików TXT + blokada path-traversal
        files_resp = client.get(f"/api/sessions/{s1_id}/files", headers=h1).get_json()
        assert len(files_resp["files"]) >= 2
        first_txt = files_resp["files"][0]["filename"]
        dl = client.get(f"/api/sessions/{s1_id}/files/{first_txt}", headers=h1)
        assert dl.status_code == 200
        assert len(dl.get_data(as_text=True)) > 20
        assert client.get(f"/api/sessions/{s1_id}/files/..%2Fconfig.json", headers=h1).status_code == 404

        # Endpoint /api/data/stability — tryb pary (TIE, MTIE, TDEV + maska PRTC-A)
        stab = client.get(
            f"/api/data/stability?mode=pair&input1=1&input2=2&session_id={s1_id}&tau0=auto&mask=prtc_a&remove_drift=1",
            headers=h1,
        )
        assert stab.status_code == 200
        sj = stab.get_json()
        assert sj["sample_count"] == 8
        assert sj["tau0_s"] == 1.0
        assert len(sj["tie"]["points"]) == 8
        assert len(sj["mtie"]) >= 3
        assert len(sj["tdev"]) >= 2
        assert sj["masks"]["mtie"]["name"] == "prtc_a"

        # Endpoint /api/data/stability — tryb pojedynczego kanału + ręczne tau0
        stab_ch = client.get(
            f"/api/data/stability?mode=channel&input1=1&session_id={s2_id}&tau0=1.0&grid=octave",
            headers=h2,
        )
        assert stab_ch.status_code == 200
        assert stab_ch.get_json()["sample_count"] == 6

        # Eksport CSV wyników TIE i MTIE/TDEV
        csv_mtie = client.get(
            f"/api/data/stability/export?mode=pair&input1=1&input2=2&session_id={s1_id}&section=mtie_tdev",
            headers=h1,
        )
        assert csv_mtie.status_code == 200
        assert "tau_s,mtie_ns,tdev_ns" in csv_mtie.get_data(as_text=True)

        csv_tie = client.get(
            f"/api/data/stability/export?mode=pair&input1=1&input2=2&session_id={s1_id}&section=tie",
            headers=h1,
        )
        assert csv_tie.status_code == 200
        assert "index,t_s,timestamp_utc,tie_ns" in csv_tie.get_data(as_text=True)

        # Weryfikacja 4 zakładek i trybu 100% offline na stronie głównej
        client.post("/login", data={"username": "operator1", "password": "tdc-password-1"})
        html = client.get("/").get_data(as_text=True)
        for label in ("Główny", "Ustawienia", "Archiwum", "Pomoc", "TIE", "MTIE", "TDEV"):
            assert label in html
        assert 'src="http' not in html and 'href="http' not in html and "https://" not in html
    finally:
        ctrl.shutdown()
