"""Testy automatycznego wykrywania portów szeregowych oraz spójności skryptów instalacyjnych."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.device import SerialTDCDevice, detect_serial_port


ROOT = Path(__file__).resolve().parent.parent


def test_detect_serial_port_prefers_usb_adapters():
    ports = [
        {"device": "/dev/ttyS0", "description": "Standard Serial", "hwid": "PNP0501"},
        {"device": "/dev/ttyUSB0", "description": "FT232R USB UART", "hwid": "USB VID:PID=0403:6001"},
    ]
    assert detect_serial_port(ports) == "/dev/ttyUSB0"
    assert detect_serial_port([]) is None


def test_detect_serial_port_prefers_tia_ft232h_over_other_usb():
    ports = [
        {"device": "/dev/ttyUSB0", "description": "CP2102 USB UART", "hwid": "USB VID:PID=10C4:EA60"},
        {
            "device": "/dev/ttyUSB2",
            "description": "Single RS232-HS",
            "hwid": "USB VID:PID=0403:6014 SER=0 LOCATION=1-1.6",
        },
    ]
    assert detect_serial_port(ports) == "/dev/ttyUSB2"


def test_serial_device_recovers_after_ttyusb_port_hop():
    """Po resecie USB (np. ttyUSB1 -> ttyUSB2) SerialTDCDevice automatycznie odnajduje FTDI FT232H."""
    import serial

    dev = SerialTDCDevice("/dev/ttyUSB1", 115200)
    dev._last_hwid = "USB VID:PID=0403:6014 SER=0 LOCATION=1-1.6"

    fake_ser = MagicMock()
    fake_ser.is_open = True

    def fake_serial_open(port, *args, **kwargs):
        if port == "/dev/ttyUSB1":
            raise serial.SerialException("[Errno 2] could not open port /dev/ttyUSB1")
        return fake_ser

    ports_after_reset = [
        {"device": "/dev/ttyS0", "description": "Standard Serial", "hwid": "PNP0501"},
        {
            "device": "/dev/ttyUSB2",
            "description": "Single RS232-HS",
            "hwid": "USB VID:PID=0403:6014 SER=0 LOCATION=1-1.6",
        },
    ]

    with patch("core.device.list_available_serial_ports", return_value=ports_after_reset), patch(
        "core.device.serial.Serial", side_effect=fake_serial_open
    ) as mock_serial:
        dev.connect()
        assert dev.is_connected is True
        assert dev.resolved_port == "/dev/ttyUSB2"
        assert mock_serial.call_count == 2
        dev.disconnect()


def test_serial_device_auto_port_resolves_and_fails_cleanly():
    dev = SerialTDCDevice("auto", 115200)
    with patch("core.device.detect_serial_port", return_value=None):
        with pytest.raises(ConnectionError, match="auto"):
            dev.connect()

    fake_ser = MagicMock()
    fake_ser.is_open = True
    with patch("core.device.detect_serial_port", return_value="/dev/ttyUSB0"), patch(
        "core.device.serial.Serial", return_value=fake_ser
    ) as mock_serial:
        dev.connect()
        mock_serial.assert_called_once_with("/dev/ttyUSB0", 115200, timeout=1.0, write_timeout=1.0)
        assert dev.resolved_port == "/dev/ttyUSB0"
        dev.disconnect()


def test_linux_shell_scripts_use_lf_and_valid_shebang():
    sh_files = sorted(ROOT.glob("*.sh"))
    expected = {"install.sh", "install_service.sh", "start.sh", "cli.sh", "prepare_offline.sh"}
    assert expected.issubset({p.name for p in sh_files})

    for sh in sh_files:
        raw = sh.read_bytes()
        assert b"\r\n" not in raw, f"Plik {sh.name} zawiera końce linii CRLF (zepsuje uruchomienie na Linuxie)!"
        assert raw.startswith(b"#!/usr/bin/env bash\n"), f"Plik {sh.name} musi zaczynać się od '#!/usr/bin/env bash'"


def test_windows_batch_scripts_exist():
    for name in ("install.bat", "start.bat", "cli.bat", "prepare_offline.bat"):
        assert (ROOT / name).is_file(), f"Brak skryptu Windows: {name}"
