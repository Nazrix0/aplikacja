"""Testy limitu czasu pomiaru (1h/1d/własny), retry + auto-reconnect, zapisu błędów i migracji bazy."""

from __future__ import annotations

import base64
import sqlite3
import time

import pytest

from api.app import create_app
from core.config import ConfigManager
from core.controller import TDCController, parse_duration_seconds
from core.simulator import MockTDCDevice
from core.storage import MeasurementStorage
from users import get_user


def test_parse_duration_seconds_variants():
    assert parse_duration_seconds(None) == 0.0
    assert parse_duration_seconds(0) == 0.0
    assert parse_duration_seconds("0") == 0.0
    assert parse_duration_seconds("30s") == 30.0
    assert parse_duration_seconds("10m") == 600.0
    assert parse_duration_seconds("1h") == 3600.0
    assert parse_duration_seconds("6h") == 21600.0
    assert parse_duration_seconds("1d") == 86400.0
    assert parse_duration_seconds("1.5h") == 5400.0
    assert parse_duration_seconds(120) == 120.0
    with pytest.raises(ValueError):
        parse_duration_seconds("abc")
    with pytest.raises(ValueError):
        parse_duration_seconds(-5)


def test_measurement_auto_stops_after_duration(tmp_path):
    cfg_mgr = ConfigManager(
        path=str(tmp_path / "config.json"),
        initial_data={
            "device": {"mode": "mock"},
            "measurement": {"active_channels": [1, 2], "read_interval": 0.01},
            "storage": {"output_dir": str(tmp_path / "wyniki")},
        },
    )
    storage = MeasurementStorage(output_dir=str(tmp_path / "wyniki"))
    mock_dev = MockTDCDevice(active_channels=[1, 2], pulse_interval_s=0.02, seed=4)
    ctrl = TDCController(cfg_mgr, storage, device=mock_dev, auto_connect=True)
    try:
        res = ctrl.start_measurement(get_user("operator1"), limit=0, session_name="timed", duration_seconds="0.18s")
        sid = res["session"]["id"]
        assert res["session"]["duration_limit_s"] == pytest.approx(0.18)

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and ctrl.get_status()["is_measuring"]:
            time.sleep(0.02)

        assert ctrl.get_status()["is_measuring"] is False
        sess = storage.get_session(sid)
        assert sess["status"] == "completed"
        assert sess["sample_count"] > 0
        assert sess["error_message"] is None
    finally:
        ctrl.shutdown()


def test_transient_serial_error_retries_and_recovers(tmp_path):
    """Chwilowe rozłączenie/timeout portu nie ubija pomiaru — backend ponawia i łączy ponownie."""
    cfg_mgr = ConfigManager(
        path=str(tmp_path / "config.json"),
        initial_data={
            "device": {"mode": "mock"},
            "measurement": {"active_channels": [1, 2], "read_interval": 0.01},
            "storage": {"output_dir": str(tmp_path / "wyniki")},
        },
    )
    storage = MeasurementStorage(output_dir=str(tmp_path / "wyniki"))
    mock_dev = MockTDCDevice(active_channels=[1, 2], pulse_interval_s=0.01, seed=11)

    # Zasymuluj 2 chwilowe błędy USB na początku, potem normalną pracę
    orig_get_count = mock_dev.get_data_count
    fail_state = {"remaining": 2}

    def flaky_get_count():
        if fail_state["remaining"] > 0:
            fail_state["remaining"] -= 1
            mock_dev.disconnect()
            raise ConnectionError("Chwilowy timeout portu USB")
        return orig_get_count()

    mock_dev.get_data_count = flaky_get_count

    ctrl = TDCController(cfg_mgr, storage, device=mock_dev, auto_connect=True)
    ctrl.max_consecutive_errors = 4
    ctrl.retry_base_delay = 0.01

    try:
        res = ctrl.start_measurement(get_user("operator1"), limit=4, session_name="flaky_recover")
        sid = res["session"]["id"]

        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and ctrl.get_status()["is_measuring"]:
            time.sleep(0.02)

        sess = storage.get_session(sid)
        assert sess["status"] == "completed"
        assert sess["sample_count"] == 4
        assert sess["error_message"] is None
        levels = [e["level"] for e in sess["error_log"]]
        assert "WARNING" in levels
        assert "INFO" in levels  # wpis o udanym reconnect
    finally:
        ctrl.shutdown()


def test_persistent_error_records_error_message_and_log_in_sqlite_and_api(tmp_path):
    cfg_mgr = ConfigManager(
        path=str(tmp_path / "config.json"),
        initial_data={
            "device": {"mode": "mock"},
            "measurement": {"active_channels": [1, 2], "read_interval": 0.01},
            "storage": {"output_dir": str(tmp_path / "wyniki")},
        },
    )
    storage = MeasurementStorage(output_dir=str(tmp_path / "wyniki"))
    mock_dev = MockTDCDevice(active_channels=[1, 2], pulse_interval_s=0.01, seed=12)

    def always_fail():
        raise ConnectionError("Odłączono fizyczny kabel USB")

    mock_dev.get_data_count = always_fail

    ctrl = TDCController(cfg_mgr, storage, device=mock_dev, auto_connect=True)
    ctrl.max_consecutive_errors = 3
    ctrl.retry_base_delay = 0.01
    app = create_app(ctrl, storage, secret_key="err-test")
    app.config["TESTING"] = True
    client = app.test_client()
    auth = {"Authorization": "Basic " + base64.b64encode(b"operator1:tdc-password-1").decode("ascii")}

    try:
        r_start = client.post(
            "/api/device/measurement/start",
            json={"limit": 0, "duration": "1h", "name": "broken_run"},
            headers=auth,
        )
        assert r_start.status_code == 200
        sid = r_start.get_json()["session"]["id"]

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and ctrl.get_status()["is_measuring"]:
            time.sleep(0.02)

        detail = client.get(f"/api/sessions/{sid}", headers=auth).get_json()["session"]
        assert detail["status"] == "error"
        assert detail["duration_limit_s"] == 3600.0
        assert "Odłączono fizyczny kabel USB" in (detail["error_message"] or "")
        assert any(e["level"] == "ERROR" for e in detail["error_log"])
        assert len(detail["error_log"]) >= 4  # 3x WARNING + 1x ERROR

        st = client.get("/api/status", headers=auth).get_json()
        assert st["last_error_session_id"] == sid
        assert "Odłączono fizyczny kabel USB" in (st["last_error"] or "")
    finally:
        ctrl.shutdown()


def test_storage_auto_migrates_legacy_sessions_table(tmp_path):
    """Sprawdza automatyczną migrację starszej bazy SQLite (bez duration_limit_s/error_message/error_log)."""
    db_path = tmp_path / "baza_lokalna.db"
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute(
            """
            CREATE TABLE sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                username TEXT NOT NULL,
                folder TEXT NOT NULL,
                started_at TEXT NOT NULL,
                stopped_at TEXT,
                status TEXT NOT NULL,
                sample_limit INTEGER DEFAULT 0,
                active_channels TEXT NOT NULL,
                config_snapshot TEXT,
                sample_count INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            INSERT INTO sessions (name, username, folder, started_at, status, active_channels, sample_count)
            VALUES ('stara_sesja', 'operator1', 'operator1', '2026-12-01T10:00:00Z', 'completed', '[1, 2]', 42)
            """
        )
    conn.close()

    storage = MeasurementStorage(output_dir=str(tmp_path), save_txt_files=False)
    try:
        old_sess = storage.get_session(1)
        assert old_sess["name"] == "stara_sesja"
        assert old_sess["duration_limit_s"] == 0.0
        assert old_sess["error_message"] is None
        assert old_sess["error_log"] == []

        storage.append_session_error(1, "ERROR", "Testowy wpis po migracji")
        updated = storage.get_session(1)
        assert updated["error_message"] == "Testowy wpis po migracji"
        assert len(updated["error_log"]) == 1
    finally:
        storage.close_all()


def test_controller_recovers_orphaned_running_sessions_on_startup(tmp_path):
    """Osierocone sesje 'running' pozostałe po awarii/restarcie muszą przejść w 'error' przy starcie serwera."""
    storage = MeasurementStorage(output_dir=str(tmp_path / "wyniki"), save_txt_files=False)
    orphan = storage.create_session("operator1", "operator1", [1, 2], name="przerwana_pradem")
    finished = storage.create_session("operator2", "operator2", [1, 2], name="zakonczona_ok")
    storage.finish_session(finished["id"], status="completed")

    cfg_mgr = ConfigManager(
        path=str(tmp_path / "config.json"),
        initial_data={
            "device": {"mode": "mock"},
            "storage": {"output_dir": str(tmp_path / "wyniki")},
        },
    )
    mock_dev = MockTDCDevice(active_channels=[1, 2])
    ctrl = TDCController(cfg_mgr, storage, device=mock_dev, auto_connect=False)
    try:
        s_orphan = storage.get_session(orphan["id"])
        s_ok = storage.get_session(finished["id"])

        assert s_orphan["status"] == "error"
        assert s_orphan["stopped_at"] is not None
        assert "restart" in (s_orphan["error_message"] or "").lower()
        assert any(e["level"] == "ERROR" for e in s_orphan["error_log"])

        # Zakończona sesja nie została ruszona
        assert s_ok["status"] == "completed"
        assert s_ok["error_message"] is None
    finally:
        ctrl.shutdown()
