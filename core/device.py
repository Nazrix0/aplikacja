"""Obsługa portu szeregowego dla PIK Time Systems TIA-V110 (bezpieczna wątkowo, bez deadlocka)."""

from abc import ABC, abstractmethod
import logging
import threading
import time
from typing import Dict, List, Optional

import serial
from serial.tools import list_ports

from core.command_patterns import (
    parse_data_count_response,
    parse_ref_clk_response,
    parse_threshold_response,
)

logger = logging.getLogger(__name__)


def list_available_serial_ports() -> List[Dict[str, str]]:
    """Zwraca listę wykrytych portów COM / ttyUSB / ttyACM w systemie."""
    ports = []
    try:
        for port in list_ports.comports():
            ports.append(
                {
                    "device": port.device,
                    "description": port.description or "",
                    "hwid": port.hwid or "",
                }
            )
    except Exception as exc:
        logger.warning("Nie udało się wylistować portów szeregowych: %s", exc)
    return ports


def detect_serial_port(ports: Optional[List[Dict[str, str]]] = None) -> Optional[str]:
    """
    Automatycznie wybiera najbardziej prawdopodobny port USB/Serial dla TIA-V110.
    Preferuje konwertery USB-Serial (ttyUSB, ttyACM, USB/FTDI/CP210/CH340/PIK),
    a w ostateczności zwraca pierwszy dostępny port w systemie.
    """
    candidates = list_available_serial_ports() if ports is None else ports
    if not candidates:
        return None

    preferred_markers = ("pik", "tia", "ttyusb", "ttyacm", "usb", "ftdi", "cp210", "ch340")
    for item in candidates:
        blob = f"{item.get('device', '')} {item.get('description', '')} {item.get('hwid', '')}".lower()
        if any(marker in blob for marker in preferred_markers):
            return item["device"]

    return candidates[0]["device"]


class BaseTDCDevice(ABC):
    """Wspólny interfejs dla fizycznego urządzenia Serial i symulatora Mock."""

    def __init__(self, data_cnt_command: str = "dataCnt"):
        self.data_cnt_command = data_cnt_command

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        ...

    @property
    @abstractmethod
    def mode_name(self) -> str:
        ...

    @abstractmethod
    def connect(self) -> None:
        ...

    @abstractmethod
    def disconnect(self) -> None:
        ...

    @abstractmethod
    def send_command(self, command: str, delay: Optional[float] = None) -> str:
        ...

    # --- Wysokopoziomowe komendy TIA-V110 ---

    def get_help(self) -> str:
        return self.send_command("help", delay=0.15)

    def calibrate(self) -> str:
        return self.send_command("calib", delay=0.5)

    def get_ip(self) -> str:
        return self.send_command("getIP")

    def set_ip_dhcp(self) -> str:
        return self.send_command("setIP DHCP", delay=0.2)

    def set_ip_static(self, ip: str, mask: str, gw: str, dns: str) -> str:
        return self.send_command(f"setIP Static {ip} {mask} {gw} {dns}", delay=0.2)

    def set_threshold(self, channel: int, value: float) -> str:
        return self.send_command(f"setThresh {channel} {value}")

    def get_threshold(self, channel: int) -> Optional[float]:
        resp = self.send_command(f"getThresh {channel}")
        return parse_threshold_response(resp)

    def set_edge(self, channel: int, edge: str) -> str:
        if edge not in ("r", "f"):
            raise ValueError("Zbocze musi być równe 'r' (rosnące) lub 'f' (opadające).")
        return self.send_command(f"edge {channel} {edge}")

    def set_ref_clk(self, mode: str) -> str:
        if mode not in ("int", "ext"):
            raise ValueError("Zegar referencyjny musi być równy 'int' lub 'ext'.")
        return self.send_command(f"setRefClk {mode}")

    def get_ref_clk(self) -> Optional[str]:
        resp = self.send_command("getRefClk")
        return parse_ref_clk_response(resp)

    def set_meas_mode_ti(self) -> str:
        return self.send_command("measModeTI")

    def start_measurement(self, limit: int = 0) -> str:
        if limit < 0:
            raise ValueError("Limit próbek nie może być ujemny.")
        return self.send_command(f"measStart {limit}")

    def stop_measurement(self) -> str:
        return self.send_command("measStop")

    def get_data_count(self) -> int:
        resp = self.send_command(self.data_cnt_command, delay=0.015)
        return parse_data_count_response(resp)

    def read_data_hex(self, count: int) -> str:
        return self.send_command(f"dataRd {count} hex", delay=0.04)

    def read_ti(self) -> str:
        return self.send_command("tiRd", delay=0.05)


class SerialTDCDevice(BaseTDCDevice):
    """Komunikacja z fizycznym konwerterem TIA-V110 przez port szeregowy (USB/COM)."""

    def __init__(
        self,
        port: str,
        baudrate: int = 115200,
        timeout: float = 1.0,
        command_delay: float = 0.05,
        data_cnt_command: str = "dataCnt",
    ):
        super().__init__(data_cnt_command=data_cnt_command)
        self.port = port
        self.resolved_port: Optional[str] = None
        self.baudrate = baudrate
        self.timeout = timeout
        self.write_timeout = timeout
        self.command_delay = command_delay
        self.ser: Optional[serial.Serial] = None
        # RLock zapobiega deadlockowi gdy send_command wywoła disconnect() przy błędzie portu
        self._lock = threading.RLock()

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return bool(self.ser and self.ser.is_open)

    @property
    def mode_name(self) -> str:
        return "serial"

    def connect(self) -> None:
        with self._lock:
            if self.ser and self.ser.is_open:
                return

            target_port = self.port
            if str(self.port).strip().lower() == "auto":
                detected = detect_serial_port()
                if not detected:
                    raise ConnectionError(
                        "Tryb 'auto': nie wykryto żadnego portu szeregowego. "
                        "Podłącz konwerter TIA-V110 lub ustaw port ręcznie w config.json."
                    )
                target_port = detected
                logger.info("[Serial] Automatycznie wykryto port szeregowy: %s", target_port)

            try:
                self.ser = serial.Serial(
                    target_port,
                    self.baudrate,
                    timeout=self.timeout,
                    write_timeout=self.write_timeout,
                )
                self.resolved_port = target_port
                self.ser.reset_input_buffer()
                self.ser.reset_output_buffer()
                logger.info("[Serial] Połączono z portem %s (%d bps)", target_port, self.baudrate)
            except serial.SerialException as exc:
                self.ser = None
                self.resolved_port = None
                logger.error("[Serial] Nie można otworzyć portu %s: %s", target_port, exc)
                raise ConnectionError(f"Błąd otwarcia portu szeregowego {target_port}: {exc}") from exc

    def disconnect(self) -> None:
        with self._lock:
            try:
                if self.ser and self.ser.is_open:
                    self.ser.close()
                    logger.info("[Serial] Zamknięto port szeregowy %s", self.port)
            except Exception as exc:
                logger.error("[Serial] Błąd podczas zamykania portu: %s", exc)
            finally:
                self.ser = None

    def send_command(self, command: str, delay: Optional[float] = None) -> str:
        wait_time = self.command_delay if delay is None else delay
        with self._lock:
            if not self.ser or not self.ser.is_open:
                raise ConnectionError("Port szeregowy nie jest otwarty.")

            try:
                # Oczyść ewentualne stare śmieci z bufora wejściowego przed wysłaniem nowej komendy
                if self.ser.in_waiting > 0:
                    self.ser.reset_input_buffer()

                payload = f"{command.strip()}\n".encode("utf-8")
                self.ser.write(payload)
                self.ser.flush()

                if wait_time > 0:
                    time.sleep(wait_time)

                # Odczyt wieloetapowy, aby nie ucinać dłuższych odpowiedzi (np. dataRd, help)
                chunks: List[bytes] = []
                deadline = time.monotonic() + max(self.timeout, wait_time + 0.2)
                quiet_deadline = time.monotonic() + 0.03

                while time.monotonic() < deadline:
                    waiting = self.ser.in_waiting
                    if waiting > 0:
                        chunks.append(self.ser.read(waiting))
                        quiet_deadline = time.monotonic() + 0.02
                    else:
                        if chunks and time.monotonic() >= quiet_deadline:
                            break
                        if not chunks and time.monotonic() >= quiet_deadline + 0.05:
                            break
                        time.sleep(0.005)

                return b"".join(chunks).decode("utf-8", errors="replace").strip()

            except serial.SerialTimeoutException as exc:
                logger.error("[Serial] Timeout podczas komendy '%s': %s", command, exc)
                self.disconnect()
                raise ConnectionError(f"Timeout portu szeregowego przy komendzie '{command}'") from exc
            except serial.SerialException as exc:
                logger.error("[Serial] Utracono połączenie przy komendzie '%s': %s", command, exc)
                self.disconnect()
                raise ConnectionError(f"Utracono połączenie z urządzeniem: {exc}") from exc


# Zachowanie aliasu wstecznej kompatybilności
TDCDevice = SerialTDCDevice
