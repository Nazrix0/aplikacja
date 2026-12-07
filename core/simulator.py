"""Realistyczny symulator PIK Time Systems TIA-V110 do pracy i testów bez fizycznego sprzętu."""

from __future__ import annotations

from collections import deque
from decimal import Decimal, localcontext
import random
import threading
import time
from typing import Deque, Dict, List, Optional

from core.device import BaseTDCDevice
from core.parser import CLOCK_FACTOR, DECIMAL_PREC, FINE_DIVISOR, MAX_TS_CNT


class MockTDCDevice(BaseTDCDevice):
    """
    Symuluje pełen zestaw komend TIA-V110 oraz generuje realistyczne ramki HEX (1 PPS + jitter)
    na aktywnych kanałach, umożliwiając pełne testowanie backendu, WWW, API i CLI bez sprzętu.
    """

    def __init__(
        self,
        available_channels: Optional[List[int]] = None,
        active_channels: Optional[List[int]] = None,
        pulse_interval_s: float = 0.5,
        data_cnt_command: str = "dataCnt",
        seed: Optional[int] = None,
    ):
        super().__init__(data_cnt_command=data_cnt_command)
        self._lock = threading.RLock()
        self._connected = False
        self._rng = random.Random(seed)
        self.pulse_interval_s = pulse_interval_s

        self.available_channels = list(available_channels or [1, 2, 3, 4, 5, 6])
        self.active_channels = list(active_channels or [1, 2])
        self.thresholds: Dict[int, float] = {ch: 0.8 for ch in self.available_channels}
        self.edges: Dict[int, str] = {ch: "r" for ch in self.available_channels}
        self.ref_clk: str = "int"
        self.meas_mode: str = "TI"
        self.ip_address: str = "192.168.1.2"
        self.ip_mask: str = "255.255.255.254"
        self.ip_mode: str = "DHCP"
        self.calibrated: bool = False

        self._measuring = False
        self._sample_limit = 0
        self._generated_total = 0
        self._buffer: Deque[str] = deque()
        self._stop_event = threading.Event()
        self._gen_thread: Optional[threading.Thread] = None

        self._event_counters: Dict[int, int] = {ch: 0 for ch in self.available_channels}
        # Stały offset per kanał (ns), żeby wykresy różnic A - B wyglądały realistycznie
        self._channel_offsets_ns: Dict[int, float] = {
            ch: (ch - 1) * 12.5 for ch in self.available_channels
        }
        self._tick_index = 0
        self.command_history: List[str] = []

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._connected

    @property
    def mode_name(self) -> str:
        return "mock"

    def set_active_channels(self, channels: List[int]) -> None:
        with self._lock:
            self.active_channels = list(channels)

    def connect(self) -> None:
        with self._lock:
            self._connected = True

    def disconnect(self) -> None:
        self._stop_generator()
        with self._lock:
            self._measuring = False
            self._connected = False

    def _stop_generator(self) -> None:
        self._stop_event.set()
        thread = self._gen_thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self._gen_thread = None

    def _ns_to_ts(self, ns_value: Decimal) -> tuple[int, int]:
        """Odwrotność formuły TIA-V110 w pełnej precyzji Decimal: ns -> (ts_cnt, ts_fine)."""
        with localcontext() as ctx:
            ctx.prec = DECIMAL_PREC
            ticks = ns_value / CLOCK_FACTOR
            coarse = int(ticks) % (MAX_TS_CNT + 1)
            frac = ticks - int(ticks)
            fine = max(0, min(int(frac * FINE_DIVISOR), (2 ** 14) - 1))
            return coarse, fine

    def _generate_pulse_batch(self) -> None:
        with self._lock:
            if not self._measuring:
                return
            self._tick_index += 1
            with localcontext() as ctx:
                ctx.prec = DECIMAL_PREC
                base_ns = Decimal(self._tick_index) * Decimal("1000000000")
                for ch in self.active_channels:
                    if self._sample_limit > 0 and self._generated_total >= self._sample_limit:
                        self._measuring = False
                        return
                    self._event_counters[ch] = self._event_counters.get(ch, 0) + 1
                    jitter_ns = Decimal(f"{self._rng.gauss(0.0, 0.08):.6f}")
                    drift_ns = Decimal(self._tick_index) * Decimal("0.005") * Decimal(ch)
                    offset_ns = Decimal(str(self._channel_offsets_ns.get(ch, 0.0)))
                    ts_ns = base_ns + offset_ns + drift_ns + jitter_ns
                    ts_cnt, ts_fine = self._ns_to_ts(ts_ns)
                    frame = f"{ch:02X} {self._event_counters[ch]:08X} {ts_cnt:012X} {ts_fine:04X}"
                    self._buffer.append(frame)
                    self._generated_total += 1

    def _generator_loop(self) -> None:
        while not self._stop_event.is_set():
            self._generate_pulse_batch()
            with self._lock:
                if not self._measuring:
                    break
            self._stop_event.wait(self.pulse_interval_s)

    def send_command(self, command: str, delay: Optional[float] = None) -> str:
        with self._lock:
            if not self._connected:
                raise ConnectionError("Symulator TIA-V110 nie jest połączony.")

            raw_cmd = command.strip()
            self.command_history.append(raw_cmd)
            parts = raw_cmd.split()
            if not parts:
                return ""

            verb = parts[0]
            verb_lower = verb.lower()

            if verb_lower == "help":
                return (
                    "TIA-V110 Simulator Commands:\n"
                    "  calib - Calibrate device\n"
                    "  getIP / setIP DHCP | setIP Static <ip> <mask> <gw> <dns>\n"
                    "  getThresh <ch> / setThresh <ch> <volts>\n"
                    "  edge <ch> <r|f>\n"
                    "  getRefClk / setRefClk <int|ext>\n"
                    "  measModeTI\n"
                    "  measStart <limit>\n"
                    "  measStop\n"
                    "  dataCnt\n"
                    "  dataRd <count> hex\n"
                    "  tiRd"
                )

            if verb_lower == "calib":
                self.calibrated = True
                return "Calibration successful"

            if verb_lower == "getip":
                return f"{self.ip_address} {self.ip_mask}"

            if verb_lower == "setip":
                if len(parts) >= 2 and parts[1].lower() == "dhcp":
                    self.ip_mode = "DHCP"
                    self.ip_address = "192.168.1.2"
                    self.ip_mask = "255.255.255.254"
                    return f"{self.ip_address} {self.ip_mask}"
                if len(parts) >= 6 and parts[1].lower() == "static":
                    self.ip_mode = "Static"
                    self.ip_address = parts[2]
                    self.ip_mask = parts[3]
                    return f"{self.ip_address} {self.ip_mask}"
                return "ERR Invalid setIP arguments"

            if verb_lower == "setthresh" and len(parts) >= 3:
                ch = int(parts[1])
                val = float(parts[2])
                self.thresholds[ch] = val
                return "OK"

            if verb_lower == "getthresh" and len(parts) >= 2:
                ch = int(parts[1])
                val = self.thresholds.get(ch, 0.8)
                return f"{val:.3f}"

            if verb_lower == "edge" and len(parts) >= 3:
                ch = int(parts[1])
                edge_val = parts[2].lower()
                if edge_val not in ("r", "f"):
                    return "ERR Invalid edge"
                self.edges[ch] = edge_val
                return "OK"

            if verb_lower == "setrefclk" and len(parts) >= 2:
                mode = parts[1].lower()
                if mode not in ("int", "ext"):
                    return "ERR Invalid clock mode"
                self.ref_clk = mode
                return "OK"

            if verb_lower == "getrefclk":
                return self.ref_clk

            if verb_lower == "measmodeti":
                self.meas_mode = "TI"
                return "TimeInterval mode set"

            if verb_lower == "measstart":
                limit = int(parts[1]) if len(parts) >= 2 else 0
                self._stop_generator()
                self._buffer.clear()
                self._sample_limit = max(0, limit)
                self._generated_total = 0
                self._tick_index = 0
                self._event_counters = {ch: 0 for ch in self.available_channels}
                self._measuring = True
                self._stop_event.clear()
                self._gen_thread = threading.Thread(target=self._generator_loop, daemon=True)
                self._gen_thread.start()
                return "OK"

            if verb_lower == "measstop":
                self._measuring = False
                self._stop_generator()
                return "OK"

            if verb_lower == "datacnt":
                return str(len(self._buffer))

            if verb_lower == "datard":
                count = int(parts[1]) if len(parts) >= 2 else 1
                if count > len(self._buffer):
                    return "Too much data to read, please use dataCnt command first."
                lines = [self._buffer.popleft() for _ in range(count)]
                return "\n".join(lines)

            if verb_lower == "tird":
                if len(self.active_channels) >= 2:
                    ch1, ch2 = self.active_channels[0], self.active_channels[1]
                    diff_ps = int(abs(self._channel_offsets_ns.get(ch2, 12.5) - self._channel_offsets_ns.get(ch1, 0.0)) * 1000)
                    return f"tiRd\n{ch1}-{ch2}: {diff_ps}\nOK"
                return "tiRd\nNo data\nOK"

            return f"ERR Unknown command: {verb}"
