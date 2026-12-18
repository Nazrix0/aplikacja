"""Testy ręcznego offsetu (bez uśredniania) oraz importu danych (CSV, TXT przeliczone, TXT surowe HEX) do analizy."""

from decimal import Decimal
import io

from api.app import create_app
from core.config import ConfigManager
from core.controller import TDCController
from core.parser import compute_pair_differences
from core.simulator import MockTDCDevice
from core.storage import MeasurementStorage


def _make_client(tmp_path):
    cfg_mgr = ConfigManager(
        path=str(tmp_path / "config.json"),
        initial_data={
            "device": {"mode": "mock"},
            "measurement": {"active_channels": [1, 2], "read_interval": 0.02},
            "storage": {"output_dir": str(tmp_path / "wyniki")},
        },
    )
    storage = MeasurementStorage(output_dir=str(tmp_path / "wyniki"))
    mock_dev = MockTDCDevice(active_channels=[1, 2], pulse_interval_s=0.02, seed=1)
    ctrl = TDCController(cfg_mgr, storage, device=mock_dev, auto_connect=True)
    app = create_app(ctrl, storage, secret_key="test-import-secret")
    app.config["TESTING"] = True
    client = app.test_client()
    r = client.post("/api/auth/login", json={"username": "operator1", "password": "tdc-password-1"})
    headers = {"Authorization": f"Bearer {r.get_json()['token']}"}
    return client, headers, ctrl


def test_manual_offset_subtracts_exact_constant_without_averaging():
    # Różnice: 2502158.100, 2502158.200, 2502158.300 (średnia = 2502158.200)
    # Ręczny offset = 2502158 -> wynik musi być [+0.1, +0.2, +0.3], a NIE wyzerowany wokół średniej [-0.1, 0, +0.1]!
    samples_a = [
        {"parsed_value": "1002502158.1"},
        {"parsed_value": "2002502158.2"},
        {"parsed_value": "3002502158.3"},
    ]
    samples_b = [
        {"parsed_value": "1000000000.0"},
        {"parsed_value": "2000000000.0"},
        {"parsed_value": "3000000000.0"},
    ]

    res = compute_pair_differences(samples_a, samples_b, subtract_mean=False, offset_ns="2502158")
    assert res["offset_ns"] == "2502158"
    assert res["mean_ns"] == "2502158.2"
    assert [p["display_diff_ns"] for p in res["points"]] == ["0.1", "0.2", "0.3"]
    assert [p["diff_ns"] for p in res["points"]] == ["2502158.1", "2502158.2", "2502158.3"]


def test_import_multifile_txt_and_run_full_analysis_with_manual_offset(tmp_path):
    client, headers, ctrl = _make_client(tmp_path)
    try:
        ch1_txt = (
            "PRZELICZONA WARTOSC [ns] - SESJA 9 - INPUT 1\n"
            + "-" * 50 + "\n"
            "1002502158.100000\n"
            "2002502158.221768\n"
            "3002502158.300000\n"
            "4002502158.150000\n"
            "5002502158.250000\n"
        ).encode("utf-8")
        ch2_txt = (
            "PRZELICZONA WARTOSC [ns] - SESJA 9 - INPUT 2\n"
            + "-" * 50 + "\n"
            "1000000000.000000\n"
            "2000000000.000000\n"
            "3000000000.000000\n"
            "4000000000.000000\n"
            "5000000000.000000\n"
        ).encode("utf-8")

        resp = client.post(
            "/api/sessions/import",
            data={
                "name": "import_z_archiwum",
                "files": [
                    (io.BytesIO(ch1_txt), "sesja_9_przeliczone_ch1.txt"),
                    (io.BytesIO(ch2_txt), "sesja_9_przeliczone_ch2.txt"),
                ],
            },
            content_type="multipart/form-data",
            headers=headers,
        )
        assert resp.status_code == 201
        body = resp.get_json()
        sid = body["session"]["id"]
        assert body["session"]["status"] == "imported"
        assert body["channels"] == [1, 2]
        assert body["imported_count"] == 10

        # Analiza różnicy A-B z ręcznym offsetem 2502158 ns (bez uśredniania)
        r_diff = client.get(
            f"/api/data/difference?input1=1&input2=2&session_id={sid}&offset_ns=2502158",
            headers=headers,
        )
        assert r_diff.status_code == 200
        djson = r_diff.get_json()
        assert djson["count"] == 5
        assert djson["offset_ns"] == "2502158"
        assert djson["points"][1]["display_diff_ns"] == "0.221768"
        assert djson["points"][1]["diff_ns"] == "2502158.221768"

        # Błędny offset -> 400
        assert (
            client.get(
                f"/api/data/difference?input1=1&input2=2&session_id={sid}&offset_ns=abc",
                headers=headers,
            ).status_code
            == 400
        )

        # Analiza znormalizowanego kanału (w tym auto_slope i dokładne period_sec) oraz stabilności
        r_norm = client.get(f"/api/data/channel/1?session_id={sid}&normalize=1&auto_slope=1", headers=headers)
        assert r_norm.status_code == 200
        norm_json = r_norm.get_json()
        assert norm_json["count"] == 5
        assert norm_json["stats"]["auto_fit_rate"] is True

        r_sub_sec = client.get(
            f"/api/data/channel/1?session_id={sid}&normalize=1&period_sec=1.000000063979",
            headers=headers,
        )
        assert r_sub_sec.status_code == 200
        assert r_sub_sec.get_json()["period_ns"] == "1000000063.979"

        r_stab = client.get(
            f"/api/data/stability?mode=pair&input1=1&input2=2&session_id={sid}",
            headers=headers,
        )
        assert r_stab.status_code == 200
        assert r_stab.get_json()["tie"]["count"] == 5
    finally:
        ctrl.shutdown()


def test_import_exported_csv_and_raw_hex_files(tmp_path):
    client, headers, ctrl = _make_client(tmp_path)
    try:
        # 1. Import pliku CSV w formacie eksportu aplikacji
        csv_bytes = (
            "id,session_id,timestamp_utc,channel,event_cnt,ts_cnt,ts_fine,overflow_count,raw_hex,parsed_value_ns\n"
            "1,7,2026-12-10T12:00:01Z,1,1,550000000,0,0,,1000000000.123456\n"
            "2,7,2026-12-10T12:00:01Z,2,1,550000000,0,0,,1000000000.000000\n"
            "3,7,2026-12-10T12:00:02Z,1,2,1100000000,0,0,,2000000000.223456\n"
            "4,7,2026-12-10T12:00:02Z,2,2,1100000000,0,0,,2000000000.000000\n"
        ).encode("utf-8")

        r_csv = client.post(
            "/api/sessions/import",
            data={"name": "import_csv", "files": [(io.BytesIO(csv_bytes), "sesja_7_operator1.csv")]},
            content_type="multipart/form-data",
            headers=headers,
        )
        assert r_csv.status_code == 201
        j_csv = r_csv.get_json()
        assert j_csv["channels"] == [1, 2]
        assert j_csv["imported_count"] == 4
        assert j_csv["files"][0]["format"] == "csv"

        # 2. Import surowego pliku HEX TIA-V110
        raw_hex = (
            "SUROWE DANE (HEX) - SESJA 9 - INPUT 1\n"
            + "-" * 50 + "\n"
            "01 00000001 000020C85580 0000\n"
            "01 00000002 00004190AB00 0000\n"
        ).encode("utf-8")
        r_hex = client.post(
            "/api/sessions/import",
            data={"name": "import_raw_hex", "files": [(io.BytesIO(raw_hex), "sesja_9_raw_ch1.txt")]},
            content_type="multipart/form-data",
            headers=headers,
        )
        assert r_hex.status_code == 201
        j_hex = r_hex.get_json()
        assert j_hex["channels"] == [1]
        assert j_hex["imported_count"] == 2
        assert j_hex["files"][0]["format"] == "raw_hex"
        # Sprawdź dokładność przeliczenia 0x20C85580 = 550_000_000 taktów / 0.55 = 1_000_000_000 ns
        sid_hex = j_hex["session"]["id"]
        ch1_data = client.get(f"/api/data/channel/1?session_id={sid_hex}", headers=headers).get_json()["data"]
        assert Decimal(ch1_data[0]["parsed_value"]) == Decimal("1000000000")
    finally:
        ctrl.shutdown()
