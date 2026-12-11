"""Testy bezpieczeństwa: TLS 1.3, limit 5 prób logowania, wygasanie tokenów i sesji oraz lokalny secret_key."""

import base64
import ssl
import time

import pytest

from api.app import create_app
from core.config import ConfigManager
from core.controller import TDCController
from core.simulator import MockTDCDevice
from core.storage import MeasurementStorage
from core.tls import (
    _find_openssl_binary,
    build_tls13_client_context,
    build_tls13_server_context,
    ensure_tls_certificate,
    resolve_secret_key,
)


def _make_app(
    tmp_path,
    token_ttl_seconds=43200,
    login_max_attempts=5,
    login_lockout_seconds=300,
    tls_enabled=False,
):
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
    app = create_app(
        ctrl,
        storage,
        secret_key="test-security-secret",
        token_ttl_seconds=token_ttl_seconds,
        login_max_attempts=login_max_attempts,
        login_lockout_seconds=login_lockout_seconds,
        tls_enabled=tls_enabled,
    )
    app.config["TESTING"] = True
    return app, ctrl


def test_api_login_rate_limit_blocks_after_5_failed_attempts_and_recovers(tmp_path):
    app, ctrl = _make_app(tmp_path, login_max_attempts=5, login_lockout_seconds=0.15)
    try:
        client = app.test_client()

        # Pierwsze 4 błędne próby -> 401 i odliczanie pozostałych prób
        for idx in range(1, 5):
            r = client.post("/api/auth/login", json={"username": "operator1", "password": "zle"})
            assert r.status_code == 401
            assert r.get_json()["remaining_attempts"] == 5 - idx

        # 5. błędna próba -> natychmiastowa blokada 429 + nagłówek Retry-After
        r5 = client.post("/api/auth/login", json={"username": "operator1", "password": "zle"})
        assert r5.status_code == 429
        assert int(r5.headers["Retry-After"]) >= 1
        assert r5.get_json()["remaining_attempts"] == 0

        # W trakcie blokady nawet poprawne hasło jest odrzucane (429)
        r_blocked = client.post("/api/auth/login", json={"username": "operator1", "password": "tdc-password-1"})
        assert r_blocked.status_code == 429

        # Po upływie blokady poprawne logowanie znowu działa
        time.sleep(0.2)
        r_ok = client.post("/api/auth/login", json={"username": "operator1", "password": "tdc-password-1"})
        assert r_ok.status_code == 200
        body = r_ok.get_json()
        assert body["token"]
        assert body["expires_in_seconds"] == 43200
        assert body["expires_at"]
    finally:
        ctrl.shutdown()


def test_web_login_and_basic_auth_enforce_5_attempt_limit(tmp_path):
    app, ctrl = _make_app(tmp_path, login_max_attempts=5, login_lockout_seconds=0.2)
    try:
        client = app.test_client()

        # 3 błędne próby na WWW, potem udane logowanie -> licznik musi się wyzerować
        for _ in range(3):
            r = client.post("/login", data={"username": "operator1", "password": "zle"})
            assert r.status_code == 401
        r_ok = client.post("/login", data={"username": "operator1", "password": "tdc-password-1"})
        assert r_ok.status_code == 302
        client.post("/logout")

        # Teraz 5 błędnych prób przez Basic Auth -> 5. próba daje 429
        bad_basic = base64.b64encode(b"operator1:zle").decode("ascii")
        for _ in range(4):
            r = client.get("/api/auth/me", headers={"Authorization": f"Basic {bad_basic}"})
            assert r.status_code == 401
        r5 = client.get("/api/auth/me", headers={"Authorization": f"Basic {bad_basic}"})
        assert r5.status_code == 429
        assert "Retry-After" in r5.headers
    finally:
        ctrl.shutdown()


def test_bearer_token_and_web_session_expire_after_ttl(tmp_path):
    app, ctrl = _make_app(tmp_path, token_ttl_seconds=0.15)
    try:
        client = app.test_client()
        r = client.post("/api/auth/login", json={"username": "operator2", "password": "tdc-password-2"})
        assert r.status_code == 200
        token = r.get_json()["token"]

        # Zaraz po zalogowaniu token i sesja działają
        assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200
        assert client.get("/").status_code == 200

        # Po upływie TTL oba wygasają
        time.sleep(0.22)
        assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
        assert client.get("/").status_code == 302  # przekierowanie na /login
    finally:
        ctrl.shutdown()


def test_tls13_contexts_security_headers_and_secret_key_generation(tmp_path):
    # 1. Automatyczny losowy secret_key zamiast publicznego placeholdera
    key_file = str(tmp_path / ".secret_key")
    k1 = resolve_secret_key("tdc-local-secret-change-me", key_file=key_file)
    k2 = resolve_secret_key("tdc-local-secret-change-me", key_file=key_file)
    assert len(k1) >= 64
    assert k1 == k2
    assert resolve_secret_key("wlasny-tajny-klucz", key_file=key_file) == "wlasny-tajny-klucz"

    # 2. Kontekst klienta wymusza TLS 1.3
    c_ctx = build_tls13_client_context(verify=False)
    assert c_ctx.minimum_version == ssl.TLSVersion.TLSv1_3
    assert c_ctx.maximum_version == ssl.TLSVersion.TLSv1_3

    # 3. Nagłówki bezpieczeństwa i flaga Secure cookie przy tls_enabled=True
    app, ctrl = _make_app(tmp_path, tls_enabled=True)
    try:
        assert app.config["SESSION_COOKIE_SECURE"] is True
        assert app.config["SESSION_COOKIE_HTTPONLY"] is True
        assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
        resp = app.test_client().get("/login")
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"
        assert resp.headers.get("X-Frame-Options") == "SAMEORIGIN"
        assert "Strict-Transport-Security" in resp.headers
    finally:
        ctrl.shutdown()

    # 4. Generowanie certyfikatu X.509 offline i budowa kontekstu serwera TLS 1.3
    has_crypto = False
    try:
        import cryptography  # noqa: F401
        has_crypto = True
    except ImportError:
        pass

    if has_crypto or _find_openssl_binary():
        cert_p = str(tmp_path / "certs" / "server.crt")
        key_p = str(tmp_path / "certs" / "server.key")
        c_out, k_out = ensure_tls_certificate(cert_p, key_p)
        s_ctx = build_tls13_server_context(c_out, k_out)
        assert s_ctx.minimum_version == ssl.TLSVersion.TLSv1_3
        assert s_ctx.maximum_version == ssl.TLSVersion.TLSv1_3
    else:
        pytest.skip("Brak cryptography ani openssl w lokalnym środowisku testowym")
