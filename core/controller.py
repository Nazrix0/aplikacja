"""Centralny kontroler sprzętowy TDC: zarządza stanem pomiaru, wątkami, blokadami i synchronizacją."""

import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional

from core.config import ConfigManager
from core.device import BaseTDCDevice, SerialTDCDevice, list_available_serial_ports
from core.parser import decimal_to_plain_str, parse_raw_data
from core.simulator import MockTDCDevice
from core.storage import MeasurementStorage, utc_now_iso

logger = logging.getLogger(__name__)


def parse_duration_seconds(value: Any) -> float:
    """
    Parsuje czas trwania pomiaru na sekundy:
    - liczby (np. 3600 -> 3600.0 s),
    - napisy z jednostką (np. '30s', '10m', '1h', '6h', '1d', '1.5h'),
    - None / '' / 0 -> 0.0 (brak limitu czasu).
    """
    if value is None or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        secs = float(value)
        if secs < 0:
            raise ValueError("Czas trwania pomiaru nie może być ujemny.")
        return secs

    text = str(value).strip().lower()
    if text in ("0", "none", "brak", "inf"):
        return 0.0

    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(s|sec|sek|m|min|h|godz|d|dni|day)?", text)
    if not match:
        raise ValueError(
            f"Nieprawidłowy format czasu trwania: '{value}'. Użyj np. 30s, 10m, 1h, 1d lub liczby sekund."
        )
    amount = float(match.group(1))
    unit = match.group(2) or "s"
    multipliers = {
        "s": 1.0,
        "sec": 1.0,
        "sek": 1.0,
        "m": 60.0,
        "min": 60.0,
        "h": 3600.0,
        "godz": 3600.0,
        "d": 86400.0,
        "dni": 86400.0,
        "day": 86400.0,
    }
    return amount * multipliers[unit]


class DeviceBusyError(RuntimeError):
    """Rzucany przy próbie zmiany konfiguracji urządzenia podczas trwającego pomiaru."""


class TDCController:
    """
    Jedyny właściciel połączenia ze sprzętem TIA-V110.
    Wszystkie 3 kanały sterowania (WWW, CLI, zewnętrzne API) przechodzą przez ten kontroler.
    """

    def __init__(
        self,
        config_manager: ConfigManager,
        storage: MeasurementStorage,
        device: Optional[BaseTDCDevice] = None,
        auto_connect: bool = True,
    ):
        self.config_manager = config_manager
        self.storage = storage
        self._state_lock = threading.RLock()
        self._cmd_lock = threading.RLock()

        self._device: BaseTDCDevice = device or self._build_device_from_config()

        self._is_measuring: bool = False
        self._is_busy: bool = False
        self._current_session_id: Optional[int] = None
        self._started_by: Optional[str] = None
        self._started_at: Optional[str] = None
        self._started_monotonic: Optional[float] = None
        self._sample_limit: int = 0
        self._duration_limit_s: float = 0.0
        self._sample_count: int = 0
        self._error_count: int = 0
        self._last_values: Dict[int, Dict[str, Any]] = {}
        self._last_error: Optional[str] = None
        self._last_error_session_id: Optional[int] = None

        # Parametry odporności wielogodzinnych pomiarów (retry + auto-reconnect + porcjowanie odczytu)
        self.max_consecutive_errors: int = 5
        self.retry_base_delay: float = 0.5
        self.max_read_chunk: int = 32

        self._stop_event = threading.Event()
        self._meas_thread: Optional[threading.Thread] = None

        # Domknij ewentualne osierocone sesje 'running' pozostałe po awarii / restarcie serwera
        try:
            recovered = self.storage.recover_orphaned_sessions()
            if recovered > 0:
                logger.warning(
                    "[Controller] Oznaczono %d niedomkniętych sesji 'running' jako przerwane po restarcie.",
                    recovered,
                )
        except Exception as exc:
            logger.warning("[Controller] Błąd odzyskiwania osieroconych sesji: %s", exc)

        if auto_connect:
            try:
                self.connect()
            except Exception as exc:
                self._last_error = str(exc)
                logger.warning("[Controller] Nie udało się połączyć automatycznie przy starcie: %s", exc)

    def _build_device_from_config(self) -> BaseTDCDevice:
        cfg = self.config_manager.get()
        dev_cfg = cfg["device"]
        meas_cfg = cfg["measurement"]
        mode = str(dev_cfg.get("mode", "serial")).lower()
        data_cnt_cmd = dev_cfg.get("data_cnt_command", "dataCnt")

        if mode == "mock":
            return MockTDCDevice(
                available_channels=meas_cfg.get("available_channels", [1, 2, 3, 4, 5, 6]),
                active_channels=meas_cfg.get("active_channels", [1, 2]),
                pulse_interval_s=max(0.05, float(meas_cfg.get("read_interval", 0.05)) * 10),
                data_cnt_command=data_cnt_cmd,
            )

        return SerialTDCDevice(
            port=dev_cfg["port"],
            baudrate=int(dev_cfg.get("baudrate", 115200)),
            timeout=float(dev_cfg.get("timeout", 1.0)),
            command_delay=float(dev_cfg.get("command_delay", 0.05)),
            data_cnt_command=data_cnt_cmd,
        )

    @property
    def device(self) -> BaseTDCDevice:
        return self._device

    def _ensure_not_measuring(self) -> None:
        with self._state_lock:
            if self._is_measuring:
                raise DeviceBusyError(
                    f"Pomiar jest aktywny (uruchomiony przez: {self._started_by}). "
                    "Zatrzymaj pomiar przed zmianą ustawień urządzenia."
                )

    def _ensure_connected(self) -> None:
        if not self._device.is_connected:
            self.connect()

    def _run_config_cmd(self, fn):
        self._ensure_not_measuring()
        with self._cmd_lock:
            self._ensure_connected()
            with self._state_lock:
                self._is_busy = True
            try:
                result = fn()
                with self._state_lock:
                    self._last_error = None
                return result
            except Exception as exc:
                with self._state_lock:
                    self._last_error = str(exc)
                raise
            finally:
                with self._state_lock:
                    self._is_busy = False

    # --- Połączenie i konfiguracja ---

    def connect(self) -> Dict[str, Any]:
        self._ensure_not_measuring()
        with self._cmd_lock:
            self._device.connect()
            with self._state_lock:
                self._last_error = None
            return self.get_status()

    def disconnect(self) -> Dict[str, Any]:
        self._ensure_not_measuring()
        with self._cmd_lock:
            self._device.disconnect()
            return self.get_status()

    def list_ports(self) -> List[Dict[str, str]]:
        return list_available_serial_ports()

    def update_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        """Aktualizuje config.json (port, baudrate, aktywne kanały, interwał, tryb mock/serial)."""
        self._ensure_not_measuring()

        if "measurement" in patch and "active_channels" in patch["measurement"]:
            avail = self.config_manager.get()["measurement"]["available_channels"]
            requested = [int(c) for c in patch["measurement"]["active_channels"]]
            if not requested:
                raise ValueError("Należy wybrać co najmniej jeden aktywny kanał.")
            invalid = [c for c in requested if c not in avail]
            if invalid:
                raise ValueError(f"Nieprawidłowe kanały: {invalid}. Dostępne: {avail}")
            patch["measurement"]["active_channels"] = sorted(set(requested))

        old_dev_cfg = self.config_manager.get()["device"]
        new_cfg = self.config_manager.update(patch, persist=True)
        new_dev_cfg = new_cfg["device"]

        # Jeśli zmieniono parametry połączenia lub tryb, przebuduj obiekt urządzenia
        connection_keys = ("mode", "port", "baudrate", "timeout", "command_delay", "data_cnt_command")
        if any(old_dev_cfg.get(k) != new_dev_cfg.get(k) for k in connection_keys):
            with self._cmd_lock:
                was_connected = self._device.is_connected
                try:
                    self._device.disconnect()
                except Exception:
                    pass
                self._device = self._build_device_from_config()
                if was_connected:
                    try:
                        self._device.connect()
                    except Exception as exc:
                        self._last_error = str(exc)

        if isinstance(self._device, MockTDCDevice):
            self._device.set_active_channels(new_cfg["measurement"]["active_channels"])

        return new_cfg

    # --- Komendy TIA-V110 ---

    def get_help(self) -> str:
        return self._run_config_cmd(self._device.get_help)

    def calibrate(self) -> str:
        return self._run_config_cmd(self._device.calibrate)

    def get_ip(self) -> str:
        return self._run_config_cmd(self._device.get_ip)

    def set_ip(self, mode: str, ip: str = "", mask: str = "", gw: str = "", dns: str = "") -> str:
        if mode == "DHCP":
            return self._run_config_cmd(self._device.set_ip_dhcp)
        if mode == "Static":
            if not all([ip, mask, gw, dns]):
                raise ValueError("Dla trybu Static wymagane są pola: ip, mask, gw, dns.")
            return self._run_config_cmd(lambda: self._device.set_ip_static(ip, mask, gw, dns))
        raise ValueError("Tryb IP musi być równy 'DHCP' lub 'Static'.")

    def set_threshold(self, channel: int, value: float) -> str:
        avail = self.config_manager.get()["measurement"]["available_channels"]
        if channel not in avail:
            raise ValueError(f"Kanał {channel} spoza dostępnego zakresu {avail}.")
        resp = self._run_config_cmd(lambda: self._device.set_threshold(channel, float(value)))
        self.config_manager.update({"measurement": {"thresholds": {str(channel): float(value)}}})
        return resp

    def get_threshold(self, channel: int, from_device: bool = True) -> Optional[float]:
        avail = self.config_manager.get()["measurement"]["available_channels"]
        if channel not in avail:
            raise ValueError(f"Kanał {channel} spoza dostępnego zakresu {avail}.")
        if from_device and not self._is_measuring and self._device.is_connected:
            val = self._run_config_cmd(lambda: self._device.get_threshold(channel))
            if val is not None:
                self.config_manager.update({"measurement": {"thresholds": {str(channel): val}}})
                return val
        return self.config_manager.get()["measurement"]["thresholds"].get(str(channel))

    def refresh_thresholds(self) -> Dict[str, Optional[float]]:
        """Odczytuje aktualne progi ze sprzętu dla wszystkich dostępnych kanałów."""
        avail = self.config_manager.get()["measurement"]["available_channels"]
        results: Dict[str, Optional[float]] = {}
        for ch in avail:
            results[str(ch)] = self.get_threshold(ch, from_device=True)
        return results

    def set_edge(self, channel: int, edge: str) -> str:
        avail = self.config_manager.get()["measurement"]["available_channels"]
        if channel not in avail:
            raise ValueError(f"Kanał {channel} spoza dostępnego zakresu {avail}.")
        edge = edge.lower()
        if edge not in ("r", "f"):
            raise ValueError("Zbocze musi być równe 'r' lub 'f'.")
        resp = self._run_config_cmd(lambda: self._device.set_edge(channel, edge))
        self.config_manager.update({"measurement": {"edges": {str(channel): edge}}})
        return resp

    def set_ref_clk(self, mode: str) -> str:
        mode = mode.lower()
        if mode not in ("int", "ext"):
            raise ValueError("Zegar referencyjny musi być równy 'int' lub 'ext'.")
        resp = self._run_config_cmd(lambda: self._device.set_ref_clk(mode))
        self.config_manager.set_value("measurement", "ref_clk", mode)
        return resp

    def get_ref_clk(self, from_device: bool = True) -> str:
        if from_device and not self._is_measuring and self._device.is_connected:
            val = self._run_config_cmd(self._device.get_ref_clk)
            if val in ("int", "ext"):
                self.config_manager.set_value("measurement", "ref_clk", val)
                return val
        return self.config_manager.get()["measurement"].get("ref_clk", "int")

    def set_measurement_mode(self, mode: str = "TI") -> str:
        mode_up = mode.upper()
        if mode_up != "TI":
            raise ValueError("Aktualnie obsługiwany jest wyłącznie tryb 'TI' (measModeTI).")
        resp = self._run_config_cmd(self._device.set_meas_mode_ti)
        self.config_manager.set_value("measurement", "mode", "TI")
        return resp

    def configure_all(self) -> Dict[str, Any]:
        """Wysyła pełną konfigurację z config.json do urządzenia (calib + refClk + TI + progi + zbocza)."""
        cfg = self.config_manager.get()["measurement"]
        log: Dict[str, Any] = {}
        log["calib"] = self.calibrate()
        log["ref_clk"] = self.set_ref_clk(cfg.get("ref_clk", "int"))
        log["mode"] = self.set_measurement_mode(cfg.get("mode", "TI"))
        log["channels"] = {}
        for ch in cfg["active_channels"]:
            th = float(cfg["thresholds"].get(str(ch), 0.8))
            ed = str(cfg["edges"].get(str(ch), "r"))
            log["channels"][str(ch)] = {
                "threshold": self.set_threshold(ch, th),
                "edge": self.set_edge(ch, ed),
            }
        return log

    def get_data_count(self) -> int:
        with self._cmd_lock:
            self._ensure_connected()
            return self._device.get_data_count()

    def read_ti(self) -> str:
        with self._cmd_lock:
            self._ensure_connected()
            return self._device.read_ti()

    def send_raw_command(self, command: str) -> str:
        if not command or not command.strip():
            raise ValueError("Komenda nie może być pusta.")
        return self._run_config_cmd(lambda: self._device.send_command(command.strip()))

    # --- Start / Stop pomiaru ---

    def start_measurement(
        self,
        user: Dict[str, str],
        limit: int = 0,
        session_name: Optional[str] = None,
        duration_seconds: Any = 0.0,
    ) -> Dict[str, Any]:
        """Rozpoczyna pomiar w wątku w tle (z opcjonalnym limitem próbek i/lub czasu trwania)."""
        limit = int(limit)
        if limit < 0:
            raise ValueError("Limit próbek nie może być ujemny.")
        duration_s = parse_duration_seconds(duration_seconds)

        with self._state_lock:
            if self._is_measuring:
                raise DeviceBusyError(
                    f"Pomiar już trwa (uruchomiony przez: {self._started_by})."
                )

        cfg = self.config_manager.get()
        meas_cfg = cfg["measurement"]
        active_channels = list(meas_cfg["active_channels"])
        if not active_channels:
            raise ValueError("Brak aktywnych kanałów do pomiaru.")

        with self._cmd_lock:
            self._ensure_connected()
            if isinstance(self._device, MockTDCDevice):
                self._device.set_active_channels(active_channels)
            start_resp = self._device.start_measurement(limit)

        session_info = self.storage.create_session(
            username=user["username"],
            user_folder=user["folder"],
            active_channels=active_channels,
            sample_limit=limit,
            duration_limit_s=duration_s,
            name=session_name,
            config_snapshot=meas_cfg,
        )

        started_mono = time.monotonic()
        with self._state_lock:
            self._is_measuring = True
            self._current_session_id = session_info["id"]
            self._started_by = user["username"]
            self._started_at = utc_now_iso()
            self._started_monotonic = started_mono
            self._sample_limit = limit
            self._duration_limit_s = duration_s
            self._sample_count = 0
            self._error_count = 0
            self._last_values = {}
            self._last_error = None
            self._stop_event.clear()

            self._meas_thread = threading.Thread(
                target=self._measurement_loop,
                args=(
                    session_info["id"],
                    active_channels,
                    limit,
                    duration_s,
                    started_mono,
                    float(meas_cfg.get("read_interval", 0.05)),
                ),
                daemon=True,
                name=f"tdc-meas-{session_info['id']}",
            )
            self._meas_thread.start()

        logger.info(
            "[Controller] Start pomiaru: sesja #%s, user=%s, kanały=%s, limit=%s, czas=%.1fs",
            session_info["id"],
            user["username"],
            active_channels,
            limit,
            duration_s,
        )
        return {
            "message": start_resp or "OK",
            "session": session_info,
            "status": self.get_status(),
        }

    def stop_measurement(self, requested_by: Optional[str] = None) -> Dict[str, Any]:
        """Zatrzymuje trwający pomiar (może wywołać dowolny zalogowany użytkownik)."""
        with self._state_lock:
            was_running = self._is_measuring
            session_id = self._current_session_id
            thread = self._meas_thread
            self._stop_event.set()

        if not was_running:
            return {"message": "Pomiar nie był aktywny.", "status": self.get_status()}

        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)

        with self._state_lock:
            still_running = self._is_measuring
            if still_running:
                self._is_measuring = False
                self._current_session_id = None
                self._started_by = None
                self._started_at = None
                self._started_monotonic = None
                self._duration_limit_s = 0.0

        if not still_running:
            finished_session = self.storage.get_session(session_id) if session_id is not None else None
            return {
                "message": "Pomiar zakończył się automatycznie.",
                "session": finished_session,
                "status": self.get_status(),
            }

        with self._cmd_lock:
            try:
                if self._device.is_connected:
                    self._device.stop_measurement()
            except Exception as exc:
                logger.warning("[Controller] Błąd wysyłania measStop: %s", exc)

        finished_session = None
        if session_id is not None:
            finished_session = self.storage.finish_session(session_id, status="stopped")

        logger.info("[Controller] Stop pomiaru: sesja #%s (zatrzymał: %s)", session_id, requested_by)
        return {
            "message": "Pomiar zatrzymany.",
            "session": finished_session,
            "status": self.get_status(),
        }

    def _attempt_reconnect_during_measurement(self, session_id: int) -> None:
        """Próbuje bezpiecznie ponownie otworzyć port szeregowy bez resetowania licznika sprzętowego."""
        with self._cmd_lock:
            try:
                self._device.disconnect()
            except Exception:
                pass
            self._device.connect()
            if isinstance(self._device, MockTDCDevice):
                self._device.start_measurement(0)
            active_port = getattr(self._device, "resolved_port", None) or getattr(self._device, "port", "mock")
        self.storage.append_session_error(
            session_id,
            "INFO",
            f"Ponownie połączono z portem szeregowym ({active_port}) i wznowiono komunikację.",
        )

    def _measurement_loop(
        self,
        session_id: int,
        active_channels: List[int],
        limit: int,
        duration_limit_s: float,
        started_mono: float,
        read_interval: float,
    ) -> None:
        last_ts_by_ch: Dict[int, int] = {}
        overflow_by_ch: Dict[int, int] = {}
        final_status = "stopped"
        fatal_error: Optional[str] = None
        consecutive_errors = 0

        try:
            while not self._stop_event.is_set():
                # 1. Sprawdzenie limitu czasu trwania pomiaru (np. 1h, 1d)
                if duration_limit_s > 0 and (time.monotonic() - started_mono) >= duration_limit_s:
                    final_status = "completed"
                    logger.info(
                        "[Controller] Osiągnięto zadany czas pomiaru (%.1fs) dla sesji #%s.",
                        duration_limit_s,
                        session_id,
                    )
                    break

                try:
                    with self._cmd_lock:
                        count = self._device.get_data_count()
                        to_read = min(count, self.max_read_chunk) if count > 0 else 0
                        raw_response = self._device.read_data_hex(to_read) if to_read > 0 else ""

                    if raw_response and "Too much data" not in raw_response:
                        parsed = parse_raw_data(raw_response, last_ts_by_ch, overflow_by_ch)
                        filtered = [m for m in parsed if m.channel in active_channels]

                        if limit > 0:
                            with self._state_lock:
                                remaining = max(0, limit - self._sample_count)
                            filtered = filtered[:remaining]

                        if filtered:
                            self.storage.append_measurements(session_id, filtered)
                            now_iso = utc_now_iso()
                            with self._state_lock:
                                self._sample_count += len(filtered)
                                for m in filtered:
                                    self._last_values[m.channel] = {
                                        "timestamp": now_iso,
                                        "raw_hex": m.raw_hex,
                                        "parsed_value": decimal_to_plain_str(m.parsed_value_ns),
                                        "value_ns": float(m.parsed_value_ns),
                                        "event_cnt": m.event_cnt,
                                    }
                                reached = limit > 0 and self._sample_count >= limit
                            if reached:
                                final_status = "completed"
                                break

                    # Pomyślna iteracja resetuje licznik kolejnych błędów
                    consecutive_errors = 0

                except Exception as exc:
                    consecutive_errors += 1
                    err_text = f"{type(exc).__name__}: {exc}"
                    logger.warning(
                        "[Controller] Chwilowy błąd sesji #%s (%d/%d): %s",
                        session_id,
                        consecutive_errors,
                        self.max_consecutive_errors,
                        err_text,
                    )
                    with self._state_lock:
                        self._error_count += 1
                        self._last_error = err_text
                        self._last_error_session_id = session_id

                    try:
                        self.storage.append_session_error(
                            session_id,
                            "WARNING",
                            f"Próba {consecutive_errors}/{self.max_consecutive_errors} — {err_text}",
                        )
                    except Exception:
                        pass

                    if consecutive_errors >= self.max_consecutive_errors:
                        fatal_error = (
                            f"Przerwano pomiar po {consecutive_errors} kolejnych błędach. "
                            f"Ostatni błąd: {err_text}"
                        )
                        final_status = "error"
                        logger.error("[Controller] Sesja #%s zakończona błędem: %s", session_id, fatal_error)
                        with self._state_lock:
                            self._last_error = fatal_error
                            self._last_error_session_id = session_id
                        try:
                            self.storage.append_session_error(session_id, "ERROR", fatal_error)
                        except Exception:
                            pass
                        break

                    # Krótki backoff przed ponowieniem i próba auto-reconnect jeśli port rozłączony
                    backoff = min(self.retry_base_delay * (2 ** (consecutive_errors - 1)), 5.0)
                    if self._stop_event.wait(backoff):
                        break

                    if not self._device.is_connected or isinstance(exc, ConnectionError):
                        try:
                            self._attempt_reconnect_during_measurement(session_id)
                        except Exception as re_exc:
                            logger.warning("[Controller] Reconnect nie powiódł się: %s", re_exc)
                            try:
                                self.storage.append_session_error(
                                    session_id,
                                    "WARNING",
                                    f"Nieudane ponowne połączenie: {type(re_exc).__name__}: {re_exc}",
                                )
                            except Exception:
                                pass
                    continue

                # Czekaj interwał (ale nie dłużej niż pozostały czas limitu)
                wait_s = max(0.01, read_interval)
                if duration_limit_s > 0:
                    rem = duration_limit_s - (time.monotonic() - started_mono)
                    if rem <= 0:
                        final_status = "completed"
                        break
                    wait_s = min(wait_s, rem)
                self._stop_event.wait(wait_s)

        except Exception as exc:
            fatal_error = f"Nieoczekiwany błąd krytyczny pętli: {type(exc).__name__}: {exc}"
            final_status = "error"
            logger.error("[Controller] Błąd krytyczny sesji #%s: %s", session_id, fatal_error)
            with self._state_lock:
                self._last_error = fatal_error
                self._last_error_session_id = session_id
            try:
                self.storage.append_session_error(session_id, "ERROR", fatal_error)
            except Exception:
                pass
        finally:
            if final_status in ("completed", "error"):
                with self._cmd_lock:
                    try:
                        if self._device.is_connected:
                            self._device.stop_measurement()
                    except Exception:
                        pass
                self.storage.finish_session(session_id, status=final_status, error_message=fatal_error)
                with self._state_lock:
                    self._is_measuring = False
                    self._current_session_id = None
                    self._started_by = None
                    self._started_at = None
                    self._started_monotonic = None
                    self._duration_limit_s = 0.0

    def get_status(self) -> Dict[str, Any]:
        cfg = self.config_manager.get()
        with self._state_lock:
            elapsed_s = (
                round(time.monotonic() - self._started_monotonic, 1)
                if (self._is_measuring and self._started_monotonic is not None)
                else 0.0
            )
            remaining_s = (
                round(max(0.0, self._duration_limit_s - elapsed_s), 1)
                if (self._is_measuring and self._duration_limit_s > 0)
                else None
            )
            return {
                "connected": self._device.is_connected,
                "device_mode": self._device.mode_name,
                "port": getattr(self._device, "resolved_port", None) or cfg["device"]["port"],
                "configured_port": cfg["device"]["port"],
                "baudrate": cfg["device"]["baudrate"],
                "data_cnt_command": cfg["device"].get("data_cnt_command", "dataCnt"),
                "is_measuring": self._is_measuring,
                "is_busy": self._is_busy,
                "current_session_id": self._current_session_id,
                "started_by": self._started_by,
                "started_at": self._started_at,
                "sample_count": self._sample_count,
                "sample_limit": self._sample_limit,
                "duration_limit_s": self._duration_limit_s,
                "elapsed_s": elapsed_s,
                "remaining_s": remaining_s,
                "error_count": self._error_count,
                "available_channels": cfg["measurement"]["available_channels"],
                "active_channels": cfg["measurement"]["active_channels"],
                "thresholds": cfg["measurement"]["thresholds"],
                "edges": cfg["measurement"]["edges"],
                "ref_clk": cfg["measurement"]["ref_clk"],
                "measurement_mode": cfg["measurement"]["mode"],
                "read_interval": cfg["measurement"]["read_interval"],
                "detrend_period_ns": cfg["measurement"]["detrend_period_ns"],
                "last_values": {str(k): v for k, v in self._last_values.items()},
                "last_error": self._last_error,
                "last_error_session_id": self._last_error_session_id,
            }

    def shutdown(self) -> None:
        """Bezpieczne zatrzymanie kontrolera przy zamykaniu serwera."""
        try:
            self.stop_measurement(requested_by="system_shutdown")
        except Exception:
            pass
        try:
            self._device.disconnect()
        except Exception:
            pass
        self.storage.close_all()
