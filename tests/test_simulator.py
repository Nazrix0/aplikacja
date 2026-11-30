"""Testy symulatora TIA-V110 — pełny zestaw komend i generowanie próbek."""

import time

from core.parser import parse_raw_frames
from core.simulator import MockTDCDevice


def test_simulator_all_configuration_commands():
    dev = MockTDCDevice(active_channels=[1, 2], pulse_interval_s=0.02, seed=42)
    dev.connect()
    try:
        assert dev.is_connected is True
        assert "TIA-V110" in dev.get_help()
        assert dev.calibrate() == "Calibration successful"
        assert dev.set_meas_mode_ti() == "TimeInterval mode set"

        assert dev.set_threshold(1, 1.25) == "OK"
        assert dev.get_threshold(1) == 1.25

        assert dev.set_edge(2, "f") == "OK"
        assert dev.edges[2] == "f"

        assert dev.set_ref_clk("ext") == "OK"
        assert dev.get_ref_clk() == "ext"

        assert dev.set_ip_static("10.0.0.5", "255.255.255.0", "10.0.0.1", "8.8.8.8") == "10.0.0.5 255.255.255.0"
        assert dev.get_ip() == "10.0.0.5 255.255.255.0"

        assert dev.set_ip_dhcp() == "192.168.1.2 255.255.255.254"
        assert "tiRd" in dev.read_ti()
    finally:
        dev.disconnect()


def test_simulator_datacnt_casing_and_measurement_limit():
    dev = MockTDCDevice(active_channels=[1, 2], pulse_interval_s=0.01, seed=7)
    dev.connect()
    try:
        assert dev.start_measurement(limit=6) == "OK"

        # Poczekaj na wygenerowanie 6 próbek (3 paczki po 2 kanały)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if dev.get_data_count() >= 6:
                break
            time.sleep(0.01)

        # Weryfikacja wariantów wielkości liter komendy dataCnt / DataCnt / dataCNT
        assert int(dev.send_command("dataCnt")) == 6
        assert int(dev.send_command("DataCnt")) == 6
        assert int(dev.send_command("dataCNT")) == 6

        # Próba odczytu większej ilości niż w buforze
        assert "Too much data" in dev.read_data_hex(99)

        raw = dev.read_data_hex(6)
        frames = parse_raw_frames(raw)
        assert len(frames) == 6
        assert {f.channel for f in frames} == {1, 2}
        assert dev.get_data_count() == 0
    finally:
        dev.disconnect()
