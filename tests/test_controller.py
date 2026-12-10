"""Testy kontrolera sprzętowego TDC: cykl pomiaru, blokady, wieloużytkownikowy stop i brak deadlocka."""

import time
from unittest.mock import MagicMock

import pytest
import serial

from core.config import ConfigManager
from core.controller import DeviceBusyError, TDCController
from core.device import SerialTDCDevice
from core.simulator import MockTDCDevice
from core.storage import MeasurementStorage
from users import get_user


def _build_controller(tmp_path, pulse_interval_s=0.01):
    cfg_path = str(tmp_path / "config.json")
    cfg_mgr = ConfigManager(
        path=cfg_path,
        initial_data={
            "device": {"mode": "mock"},
            "measurement": {"active_channels": [1, 2], "read_interval": 0.01},
            "storage": {"output_dir": str(tmp_path / "wyniki")},
        },
    )
    storage = MeasurementStorage(output_dir=str(tmp_path / "wyniki"))
    mock_dev = MockTDCDevice(active_channels=[1, 2], pulse_interval_s=pulse_interval_s, seed=1)
    ctrl = TDCController(cfg_mgr, storage, device=mock_dev, auto_connect=True)
    return ctrl, storage


def test_controller_measurement_locking_and_multiuser_stop(tmp_path):
    ctrl, storage = _build_controller(tmp_path, pulse_interval_s=0.02)
    try:
        u1 = get_user("operator1")
        u2 = get_user("operator2")

        res = ctrl.start_measurement(u1, limit=0, session_name="test_lock")
        session_id = res["session"]["id"]

        st = ctrl.get_status()
        assert st["is_measuring"] is True
        assert st["started_by"] == "operator1"

        # Próba zmiany parametrów w trakcie pomiaru musi zostać zablokowana
        with pytest.raises(DeviceBusyError):
            ctrl.calibrate()
        with pytest.raises(DeviceBusyError):
            ctrl.set_threshold(1, 1.0)
        with pytest.raises(DeviceBusyError):
            ctrl.set_edge(1, "f")
        with pytest.raises(DeviceBusyError):
            ctrl.set_ref_clk("ext")
        with pytest.raises(DeviceBusyError):
            ctrl.update_config({"measurement": {"active_channels": [1, 2, 3]}})

        time.sleep(0.08)

        # Drugi użytkownik może zatrzymać pomiar uruchomiony przez operator1
        stop_res = ctrl.stop_measurement(requested_by=u2["username"])
        assert stop_res["status"]["is_measuring"] is False
        assert stop_res["session"]["status"] == "stopped"
        assert stop_res["session"]["sample_count"] > 0
        assert storage.get_session(session_id)["username"] == "operator1"

        # Po zatrzymaniu można znów konfigurować
        assert ctrl.calibrate() == "Calibration successful"
    finally:
        ctrl.shutdown()


def test_controller_auto_stops_at_sample_limit(tmp_path):
    ctrl, storage = _build_controller(tmp_path, pulse_interval_s=0.01)
    try:
        u1 = get_user("operator1")
        res = ctrl.start_measurement(u1, limit=4, session_name="limited")
        sid = res["session"]["id"]

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not ctrl.get_status()["is_measuring"]:
                break
            time.sleep(0.02)

        assert ctrl.get_status()["is_measuring"] is False
        sess = storage.get_session(sid)
        assert sess["status"] == "completed"
        assert sess["sample_count"] == 4
    finally:
        ctrl.shutdown()


def test_controller_configure_all_and_channel_update(tmp_path):
    ctrl, _ = _build_controller(tmp_path)
    try:
        ctrl.update_config({"measurement": {"active_channels": [1, 2, 3]}})
        assert ctrl.get_status()["active_channels"] == [1, 2, 3]

        details = ctrl.configure_all()
        assert details["calib"] == "Calibration successful"
        assert details["ref_clk"] == "OK"
        assert set(details["channels"].keys()) == {"1", "2", "3"}
    finally:
        ctrl.shutdown()


def test_serial_device_no_deadlock_on_serial_exception():
    """Weryfikuje naprawę błędu deadlocka w SerialTDCDevice (RLock zamiast Lock)."""
    dev = SerialTDCDevice("COM99", 115200)
    fake_ser = MagicMock()
    fake_ser.is_open = True
    fake_ser.in_waiting = 0
    fake_ser.write.side_effect = serial.SerialException("Odłączono kabel USB")
    dev.ser = fake_ser

    with pytest.raises(ConnectionError):
        dev.send_command("calib")

    assert dev.is_connected is False
    fake_ser.close.assert_called_once()


def test_serial_device_disconnects_on_oserror_errno5():
    """Weryfikuje, że surowy OSError [Errno 5] (reset FTDI/USB na Linuxie) zamyka port i rzuca ConnectionError."""
    dev = SerialTDCDevice("/dev/ttyUSB1", 115200)
    fake_ser = MagicMock()
    fake_ser.is_open = True
    type(fake_ser).in_waiting = property(lambda self: (_ for _ in ()).throw(OSError(5, "Input/output error")))
    dev.ser = fake_ser

    with pytest.raises(ConnectionError, match="Input/output error"):
        dev.send_command("dataCnt")

    assert dev.is_connected is False
    fake_ser.close.assert_called_once()
