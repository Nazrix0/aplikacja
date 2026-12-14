"""Testy integracyjne REST API, autoryzacji (cookie, Bearer, Basic) oraz strony WWW offline."""

import base64
import time

import pytest

from api.app import create_app
from core.config import ConfigManager
from core.controller import TDCController
from core.simulator import MockTDCDevice
from core.storage import MeasurementStorage


@pytest.fixture
def app_ctx(tmp_path):
    cfg_mgr = ConfigManager(
        path=str(tmp_path / "config.json"),
        initial_data={
            "device": {"mode": "mock"},
            "measurement": {"active_channels": [1, 2], "read_interval": 0.01},
            "storage": {"output_dir": str(tmp_path / "wyniki")},
        },
    )
    storage = MeasurementStorage(output_dir=str(tmp_path / "wyniki"))
    mock_dev = MockTDCDevice(active_channels=[1, 2], pulse_interval_s=0.01, seed=123)
    ctrl = TDCController(cfg_mgr, storage, device=mock_dev, auto_connect=True)
    app = create_app(ctrl, storage, secret_key="test-secret")
    app.config["TESTING"] = True

    yield app, ctrl, storage

    ctrl.shutdown()


def _basic_header(user: str, password: str) -> dict:
    raw = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {raw}"}


def test_auth_required_and_all_three_auth_methods(app_ctx):
    app, _, _ = app_ctx
    client = app.test_client()

    # Bez logowania: WWW -> przekierowanie na /login, API -> 401
    assert client.get("/").status_code == 302
    assert client.get("/api/status").status_code == 401

    # Błędne dane -> 401
    assert client.post("/api/auth/login", json={"username": "operator1", "password": "wrong"}).status_code == 401

    # 1. HTTP Basic Auth
    r_basic = client.get("/api/status", headers=_basic_header("operator2", "tdc-password-2"))
    assert r_basic.status_code == 200
    assert r_basic.get_json()["user"]["username"] == "operator2"

    # 2. Bearer token
    r_login = client.post("/api/auth/login", json={"username": "operator1", "password": "tdc-password-1"})
    assert r_login.status_code == 200
    token = r_login.get_json()["token"]
    bearer = {"Authorization": f"Bearer {token}"}

    # Nowy klient używający wyłącznie Bearer tokena
    api_client = app.test_client()
    assert api_client.get("/api/auth/me", headers=bearer).get_json()["user"]["username"] == "operator1"

    # Wylogowanie unieważnia token
    assert api_client.post("/api/auth/logout", headers=bearer).status_code == 200
    assert api_client.get("/api/auth/me", headers=bearer).status_code == 401


def test_web_pages_are_100_percent_offline(app_ctx):
    app, _, _ = app_ctx
    client = app.test_client()

    login_html = client.get("/login").get_data(as_text=True)
    assert "http://" not in login_html
    assert "https://" not in login_html

    # Logowanie formularzem WWW
    resp = client.post("/login", data={"username": "operator1", "password": "tdc-password-1"}, follow_redirects=True)
    assert resp.status_code == 200
    index_html = resp.get_data(as_text=True)
    assert "TDC Control" in index_html
    assert 'src="http' not in index_html
    assert 'href="http' not in index_html
    assert "https://" not in index_html
    assert "/static/chart.js" in index_html


def test_full_api_device_control_measurement_and_data_flow(app_ctx):
    app, _, _ = app_ctx
    client = app.test_client()
    h1 = _basic_header("operator1", "tdc-password-1")
    h2 = _basic_header("operator2", "tdc-password-2")

    # Komendy konfiguracyjne
    assert client.post("/api/device/calibration", headers=h1).status_code == 200
    assert client.put("/api/device/thresholds/1", json={"value": 1.1}, headers=h1).status_code == 200
    assert client.put("/api/device/edges/2", json={"value": "f"}, headers=h1).status_code == 200
    assert client.put("/api/device/ref-clock", json={"mode": "ext"}, headers=h1).status_code == 200
    assert client.put("/api/device/measurement/mode", json={"mode": "TI"}, headers=h1).status_code == 200
    assert client.get("/api/device/ip", headers=h1).status_code == 200
    assert client.get("/api/device/help", headers=h1).status_code == 200

    # Zmiana aktywnych kanałów
    r_cfg = client.put("/api/device/config", json={"active_channels": [1, 2]}, headers=h1)
    assert r_cfg.status_code == 200
    assert r_cfg.get_json()["status"]["active_channels"] == [1, 2]

    # Start pomiaru przez operator1
    r_start = client.post("/api/device/measurement/start", json={"limit": 0, "name": "api_test"}, headers=h1)
    assert r_start.status_code == 200
    session_id = r_start.get_json()["session"]["id"]

    # Blokada zmian w trakcie pomiaru (HTTP 409)
    assert client.post("/api/device/calibration", headers=h2).status_code == 409
    assert client.put("/api/device/thresholds/1", json={"value": 0.5}, headers=h2).status_code == 409

    # operator2 widzi kto wykonuje pomiar
    st_op2 = client.get("/api/status", headers=h2).get_json()
    assert st_op2["is_measuring"] is True
    assert st_op2["started_by"] == "operator1"

    time.sleep(0.1)

    # operator2 zatrzymuje pomiar
    r_stop = client.post("/api/device/measurement/stop", headers=h2)
    assert r_stop.status_code == 200
    assert r_stop.get_json()["status"]["is_measuring"] is False

    # Dane kanałów (detrend oraz normalizacja bez 1 s z zachowaniem dryftu) i różnic par A-B
    r_ch1 = client.get(f"/api/data/channel/1?session_id={session_id}&detrend=1", headers=h2)
    assert r_ch1.status_code == 200
    assert r_ch1.get_json()["count"] > 0

    r_norm = client.get(f"/api/data/channel/1?session_id={session_id}&normalize=1", headers=h2)
    assert r_norm.status_code == 200
    norm_json = r_norm.get_json()
    assert norm_json["normalized"] is True
    assert norm_json["count"] > 0
    assert norm_json["stats"]["count"] == norm_json["count"]
    assert "normalized_ns" in norm_json["data"][0]

    r_diff = client.get(f"/api/data/difference?input1=1&input2=2&session_id={session_id}&subtract_mean=1", headers=h2)
    assert r_diff.status_code == 200
    diff_json = r_diff.get_json()
    assert diff_json["count"] > 0
    assert diff_json["unit"] == "ns"
    assert diff_json["mean_ns"] is not None

    # Eksport CSV
    r_csv = client.get(f"/api/sessions/{session_id}/export", headers=h2)
    assert r_csv.status_code == 200
    assert "parsed_value_ns" in r_csv.get_data(as_text=True)
