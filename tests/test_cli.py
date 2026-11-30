"""Testy integracyjne klienta CLI (cli.py) przeciwko aplikacji Flask (bez gniazd sieciowych)."""

import json

from api.app import create_app
from cli import TDCClient, TDCClientError, run_cli
from core.config import ConfigManager
from core.controller import TDCController
from core.simulator import MockTDCDevice
from core.storage import MeasurementStorage


class InProcessTDCClient(TDCClient):
    """Adapter TDCClient wykonujący żądania bezpośrednio przez Flask test_client (in-process)."""

    def __init__(self, flask_app):
        super().__init__(base_url="http://in-process")
        self._flask_client = flask_app.test_client()

    def _request(self, method, path, payload=None, expect_json=True):
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        resp = self._flask_client.open(
            path,
            method=method,
            json=payload if payload is not None else None,
            headers=headers,
        )
        raw = resp.get_data(as_text=True)
        if resp.status_code >= 400:
            try:
                err_msg = json.loads(raw).get("error", raw)
            except Exception:
                err_msg = raw
            raise TDCClientError(f"HTTP {resp.status_code}: {err_msg}")
        if not expect_json:
            return raw
        return json.loads(raw) if raw else {}


def test_cli_end_to_end_commands(tmp_path, capsys):
    cfg_mgr = ConfigManager(
        path=str(tmp_path / "config.json"),
        initial_data={
            "device": {"mode": "mock"},
            "measurement": {"active_channels": [1, 2], "read_interval": 0.01},
            "storage": {"output_dir": str(tmp_path / "wyniki")},
        },
    )
    storage = MeasurementStorage(output_dir=str(tmp_path / "wyniki"))
    mock_dev = MockTDCDevice(active_channels=[1, 2], pulse_interval_s=0.01, seed=9)
    ctrl = TDCController(cfg_mgr, storage, device=mock_dev, auto_connect=True)
    app = create_app(ctrl, storage, secret_key="cli-test-secret")

    def make_client():
        return InProcessTDCClient(app)

    base = ["-u", "operator3", "-p", "tdc-password-3"]
    try:
        assert run_cli(base + ["status"], client=make_client()) == 0
        out = capsys.readouterr().out
        assert "STAN URZĄDZENIA TDC" in out

        assert run_cli(base + ["calib"], client=make_client()) == 0
        assert "Calibration successful" in capsys.readouterr().out

        assert run_cli(base + ["channels", "1", "2", "3"], client=make_client()) == 0
        assert run_cli(base + ["threshold", "1", "0.95"], client=make_client()) == 0
        assert run_cli(base + ["edge", "1", "f"], client=make_client()) == 0
        assert run_cli(base + ["refclk", "ext"], client=make_client()) == 0
        assert run_cli(base + ["raw", "help"], client=make_client()) == 0
        assert "TIA-V110" in capsys.readouterr().out

        assert run_cli(base + ["start", "--limit", "4", "--name", "cli_run"], client=make_client()) == 0
        out_start = capsys.readouterr().out
        assert "folder: operator3/" in out_start

        assert run_cli(base + ["stop"], client=make_client()) == 0
        capsys.readouterr()

        assert run_cli(base + ["sessions"], client=make_client()) == 0
        out_sess = capsys.readouterr().out
        assert "cli_run" in out_sess
        assert "operator3" in out_sess

        csv_out = tmp_path / "cli_export.csv"
        assert run_cli(base + ["export", "1", "-o", str(csv_out)], client=make_client()) == 0
        assert csv_out.exists()
        assert "parsed_value_ns" in csv_out.read_text(encoding="utf-8")

        # Błędne hasło musi zwrócić kod wyjścia 1
        assert run_cli(["-u", "operator3", "-p", "zle-haslo", "status"], client=make_client()) == 1
    finally:
        ctrl.shutdown()
