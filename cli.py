"""Klient CLI do sterowania serwerem sprzętowym TDC (idealny do pracy lokalnej i przez SSH)."""

import argparse
import getpass
import json
import os
import sys
import time
from typing import Any, Dict, Optional
import urllib.error
import urllib.parse
import urllib.request

from core.tls import build_tls13_client_context


class TDCClientError(RuntimeError):
    """Błąd komunikacji z serwerem API TDC."""


class TDCClient:
    """Lekki klient HTTPS (TLS 1.3) / HTTP dla server.py (bez zewnętrznych bibliotek)."""

    def __init__(
        self,
        base_url: str = "https://127.0.0.1:5000",
        timeout: float = 10.0,
        ca_cert: Optional[str] = None,
        verify_tls: bool = False,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.token: Optional[str] = None
        self.user: Optional[Dict[str, str]] = None
        self._ssl_context = (
            build_tls13_client_context(cafile=ca_cert, verify=bool(verify_tls or ca_cert))
            if self.base_url.lower().startswith("https://")
            else None
        )

    def _request(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        expect_json: bool = True,
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers = {}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_context) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                if not expect_json:
                    return raw
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                err_msg = json.loads(body).get("error", body)
            except Exception:
                err_msg = body or exc.reason
            raise TDCClientError(f"HTTP {exc.code}: {err_msg}") from exc
        except urllib.error.URLError as exc:
            raise TDCClientError(
                f"Nie można połączyć się z serwerem {self.base_url}: {exc.reason}. "
                "Upewnij się, że server.py jest uruchomiony."
            ) from exc

    def login(self, username: str, password: str) -> Dict[str, Any]:
        res = self._request("POST", "/api/auth/login", {"username": username, "password": password})
        self.token = res["token"]
        self.user = res["user"]
        return res

    def logout(self) -> None:
        if self.token:
            try:
                self._request("POST", "/api/auth/logout")
            except Exception:
                pass
            self.token = None

    def status(self) -> Dict[str, Any]:
        return self._request("GET", "/api/status")

    def ports(self) -> Dict[str, Any]:
        return self._request("GET", "/api/device/ports")

    def connect(self) -> Dict[str, Any]:
        return self._request("POST", "/api/device/connect")

    def disconnect(self) -> Dict[str, Any]:
        return self._request("POST", "/api/device/disconnect")

    def update_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        return self._request("PUT", "/api/device/config", patch)

    def calibrate(self) -> Dict[str, Any]:
        return self._request("POST", "/api/device/calibration")

    def configure_all(self) -> Dict[str, Any]:
        return self._request("POST", "/api/device/configure-all")

    def get_threshold(self, ch: int) -> Dict[str, Any]:
        return self._request("GET", f"/api/device/thresholds/{ch}")

    def set_threshold(self, ch: int, value: float) -> Dict[str, Any]:
        return self._request("PUT", f"/api/device/thresholds/{ch}", {"value": value})

    def set_edge(self, ch: int, value: str) -> Dict[str, Any]:
        return self._request("PUT", f"/api/device/edges/{ch}", {"value": value})

    def get_ref_clk(self) -> Dict[str, Any]:
        return self._request("GET", "/api/device/ref-clock?refresh=1")

    def set_ref_clk(self, mode: str) -> Dict[str, Any]:
        return self._request("PUT", "/api/device/ref-clock", {"mode": mode})

    def get_ip(self) -> Dict[str, Any]:
        return self._request("GET", "/api/device/ip")

    def set_ip(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._request("POST", "/api/device/ip", payload)

    def start(self, limit: int = 0, name: Optional[str] = None, duration: Any = 0) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"limit": limit, "name": name}
        if duration:
            payload["duration"] = duration
        return self._request("POST", "/api/device/measurement/start", payload)

    def stop(self) -> Dict[str, Any]:
        return self._request("POST", "/api/device/measurement/stop")

    def raw(self, command: str) -> Dict[str, Any]:
        return self._request("POST", "/api/device/raw", {"command": command})

    def sessions(self, limit: int = 20) -> Dict[str, Any]:
        return self._request("GET", f"/api/sessions?limit={limit}")

    def session_detail(self, session_id: int) -> Dict[str, Any]:
        return self._request("GET", f"/api/sessions/{session_id}")

    def export_csv(self, session_id: int, channel: Optional[int] = None) -> str:
        qs = f"?channel={channel}" if channel is not None else ""
        return self._request("GET", f"/api/sessions/{session_id}/export{qs}", expect_json=False)


def _fmt_seconds(sec: Optional[float]) -> str:
    if sec is None or sec <= 0:
        return "0s"
    total = int(round(sec))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours:02d}:{mins:02d}:{secs:02d}"
    return f"{hours:02d}:{mins:02d}:{secs:02d}"


def print_status(st: Dict[str, Any]) -> None:
    print("\n--- STAN URZĄDZENIA TDC ---")
    print(f"Połączenie     : {'POŁĄCZONY' if st['connected'] else 'ROZŁĄCZONY'} (tryb: {st['device_mode']}, port: {st['port']} @ {st['baudrate']})")
    if st["is_measuring"]:
        lim = st["sample_limit"] if st["sample_limit"] > 0 else "brak"
        dur = f", pozostało: {_fmt_seconds(st.get('remaining_s'))}" if st.get("duration_limit_s", 0) > 0 else ""
        errs = f", ostrzeżenia/retry: {st['error_count']}" if st.get("error_count") else ""
        print(
            f"Pomiar         : AKTYWNY (sesja #{st['current_session_id']}, uruchomił: {st['started_by']}, "
            f"próbek: {st['sample_count']} / {lim}, czas: {_fmt_seconds(st.get('elapsed_s'))}{dur}{errs})"
        )
    else:
        print("Pomiar         : ZATRZYMANY (IDLE)")
    print(f"Aktywne kanały : {st['active_channels']} (dostępne: {st['available_channels']})")
    print(f"Zegar Ref      : {st['ref_clk']} | Tryb: {st['measurement_mode']} | Interwał: {st['read_interval']} s")
    ch_summary = ", ".join(
        f"CH{ch}: {st['thresholds'].get(str(ch))}V/{st['edges'].get(str(ch))}"
        for ch in st["available_channels"]
    )
    print(f"Kanały         : {ch_summary}")
    if st.get("last_values"):
        print("Ostatnie odczyty [ns]:")
        for ch, val in st["last_values"].items():
            print(f"  CH{ch}: {val['parsed_value']} ns (event #{val['event_cnt']})")
    if st.get("last_error"):
        sid_info = f" (sesja #{st['last_error_session_id']})" if st.get("last_error_session_id") else ""
        print(f"Ostatni błąd   : {st['last_error']}{sid_info}")


def watch_measurement(client: TDCClient) -> None:
    print("Podgląd na żywo — naciśnij Ctrl+C, aby zatrzymać pomiar...")
    try:
        while True:
            st = client.status()
            if not st["is_measuring"]:
                print("\n[Info] Pomiar zakończony.")
                if st.get("last_error"):
                    print(f"[Błąd] {st['last_error']}")
                break
            lim = f"/{st['sample_limit']}" if st["sample_limit"] > 0 else ""
            rem = f" | Pozostało: {_fmt_seconds(st.get('remaining_s'))}" if st.get("duration_limit_s", 0) > 0 else ""
            last_str = " | ".join(
                f"CH{ch}={v['value_ns']:.3f}ns" for ch, v in st.get("last_values", {}).items()
            )
            sys.stdout.write(
                f"\r[Sesja #{st['current_session_id']} | {st['started_by']}] Próbki: {st['sample_count']}{lim}{rem}  {last_str}      "
            )
            sys.stdout.flush()
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nZatrzymywanie pomiaru...")
        res = client.stop()
        print(res.get("message", "Zatrzymano."))


def interactive_menu(client: TDCClient) -> None:
    print(f"\nZalogowano jako: {client.user['display_name']} ({client.user['username']}, folder: {client.user['folder']}/)")
    while True:
        try:
            st = client.status()
            print_status(st)
        except TDCClientError as exc:
            print(f"\n[Błąd połączenia] {exc}")

        print("\n=== MENU STEROWANIA TDC (SSH / CLI) ===")
        print("  1. Start pomiaru")
        print("  2. Stop pomiaru")
        print("  3. Konfiguruj wszystko (calib + refClk + TI + kanały)")
        print("  4. Kalibracja (calib)")
        print("  5. Zmień aktywne kanały")
        print("  6. Ustaw próg napięcia kanału (setThresh)")
        print("  7. Ustaw zbocze kanału (edge)")
        print("  8. Ustaw zegar referencyjny (setRefClk)")
        print("  9. Ustaw port / baudrate / tryb (serial/mock)")
        print(" 10. Historia sesji pomiarowych")
        print(" 11. Wyślij surową komendę TIA-V110")
        print("  0. Wyjście")

        choice = input("\nWybierz opcję: ").strip()
        try:
            if choice == "0":
                break
            elif choice == "1":
                name = input("Nazwa sesji (ENTER = domyślna): ").strip() or None
                lim_raw = input("Limit próbek (0 = bez limitu): ").strip() or "0"
                dur_raw = input("Czas trwania (np. 10m, 1h, 1d, ENTER = bez limitu): ").strip() or "0"
                res = client.start(limit=int(lim_raw), name=name, duration=dur_raw)
                print(f"[OK] Rozpoczęto sesję #{res['session']['id']} w folderze {res['session']['folder']}/")
                watch = input("Śledzić pomiar na żywo? [T/n]: ").strip().lower()
                if watch in ("", "t", "y", "tak"):
                    watch_measurement(client)
            elif choice == "2":
                print("[OK]", client.stop().get("message"))
            elif choice == "3":
                print("[OK]", client.configure_all().get("message"))
            elif choice == "4":
                print("[OK]", client.calibrate().get("message"))
            elif choice == "5":
                raw = input("Podaj aktywne kanały po przecinku (np. 1,2): ").strip()
                channels = [int(x.strip()) for x in raw.split(",") if x.strip()]
                client.update_config({"active_channels": channels})
                print(f"[OK] Aktywne kanały: {channels}")
            elif choice == "6":
                ch = int(input("Numer kanału (1-6): ").strip())
                val = float(input("Próg napięcia [V] (np. 0.8): ").strip())
                print("[OK]", client.set_threshold(ch, val).get("message"))
            elif choice == "7":
                ch = int(input("Numer kanału (1-6): ").strip())
                ed = input("Zbocze (r - rosnące, f - opadające): ").strip().lower()
                print("[OK]", client.set_edge(ch, ed).get("message"))
            elif choice == "8":
                mode = input("Zegar referencyjny (int / ext): ").strip().lower()
                print("[OK]", client.set_ref_clk(mode).get("message"))
            elif choice == "9":
                ports = client.ports().get("ports", [])
                if ports:
                    print("Wykryte porty:", ", ".join(p["device"] for p in ports))
                port = input("Port (ENTER = bez zmian): ").strip()
                baud = input("Baudrate (ENTER = bez zmian): ").strip()
                mode = input("Tryb serial/mock (ENTER = bez zmian): ").strip().lower()
                patch: Dict[str, Any] = {}
                if port:
                    patch["port"] = port
                if baud:
                    patch["baudrate"] = int(baud)
                if mode in ("serial", "mock"):
                    patch["mode"] = mode
                if patch:
                    client.update_config(patch)
                    print("[OK] Zapisano ustawienia.")
            elif choice == "10":
                items = client.sessions(limit=20).get("sessions", [])
                print("\nID | Nazwa | Użytkownik | Kanały | Próbki | Status")
                print("-" * 70)
                for s in items:
                    print(f"#{s['id']} | {s['name']} | {s['username']} ({s['folder']}/) | {s['active_channels']} | {s['sample_count']} | {s['status']}")
            elif choice == "11":
                cmd = input("Komenda TIA-V110: ").strip()
                if cmd:
                    res = client.raw(cmd)
                    print(f"Odpowiedź:\n{res.get('response')}")
            else:
                print("Nieznana opcja.")
        except (TDCClientError, ValueError) as exc:
            print(f"[Błąd] {exc}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Klient CLI sterowania serwerem TDC (TIA-V110).")
    parser.add_argument("--url", default=os.environ.get("TDC_URL", "https://127.0.0.1:5000"), help="Adres URL server.py (domyślnie https://127.0.0.1:5000)")
    parser.add_argument("--ca-cert", default=os.environ.get("TDC_CA_CERT"), help="Opcjonalna ścieżka do certyfikatu PEM serwera (np. certs/server.crt)")
    parser.add_argument("--verify-tls", action="store_true", help="Wymuś ścisłą weryfikację certyfikatu TLS serwera")
    parser.add_argument("-u", "--user", default=os.environ.get("TDC_USER"), help="Login użytkownika")
    parser.add_argument("-p", "--password", default=os.environ.get("TDC_PASS"), help="Hasło użytkownika")

    sub = parser.add_subparsers(dest="command")
    sub.add_parser("status", help="Pokaż bieżący stan sprzętu i pomiaru")
    sub.add_parser("ports", help="Wylistuj wykryte porty szeregowe")
    sub.add_parser("connect", help="Połącz ze sprzętem")
    sub.add_parser("disconnect", help="Rozłącz ze sprzętem")
    sub.add_parser("calib", help="Uruchom kalibrację (calib)")
    sub.add_parser("configure-all", help="Wyślij pełną konfigurację do urządzenia")

    p_start = sub.add_parser("start", help="Rozpocznij pomiar")
    p_start.add_argument("--limit", type=int, default=0, help="Limit próbek (0 = bez limitu)")
    p_start.add_argument("--duration", default=None, help="Czas trwania pomiaru, np. 10m, 1h, 6h, 1d")
    p_start.add_argument("--name", default=None, help="Nazwa sesji")
    p_start.add_argument("--watch", action="store_true", help="Śledź pomiar na żywo (Ctrl+C zatrzymuje)")

    sub.add_parser("stop", help="Zatrzymaj trwający pomiar")

    p_ch = sub.add_parser("channels", help="Ustaw aktywne kanały, np. channels 1 2")
    p_ch.add_argument("channels", nargs="+", type=int)

    p_th = sub.add_parser("threshold", help="Odczytaj lub ustaw próg napięcia kanału")
    p_th.add_argument("channel", type=int)
    p_th.add_argument("value", nargs="?", type=float, default=None)

    p_ed = sub.add_parser("edge", help="Ustaw zbocze kanału (r lub f)")
    p_ed.add_argument("channel", type=int)
    p_ed.add_argument("value", choices=["r", "f"])

    p_clk = sub.add_parser("refclk", help="Odczytaj lub ustaw zegar referencyjny (int/ext)")
    p_clk.add_argument("mode", nargs="?", choices=["int", "ext"], default=None)

    p_ip = sub.add_parser("ip", help="Pobierz lub ustaw IP urządzenia")
    p_ip.add_argument("mode", choices=["get", "dhcp", "static"])
    p_ip.add_argument("params", nargs="*", help="Dla static: ip mask gw dns")

    p_cfg = sub.add_parser("config", help="Zmień parametry połączenia")
    p_cfg.add_argument("--port", default=None)
    p_cfg.add_argument("--baudrate", type=int, default=None)
    p_cfg.add_argument("--mode", choices=["serial", "mock"], default=None)
    p_cfg.add_argument("--interval", type=float, default=None)

    p_sess = sub.add_parser("sessions", help="Pokaż historię sesji pomiarowych")
    p_sess.add_argument("--limit", type=int, default=20)

    p_exp = sub.add_parser("export", help="Pobierz sesję jako CSV")
    p_exp.add_argument("session_id", type=int)
    p_exp.add_argument("-o", "--output", default=None, help="Plik docelowy CSV")
    p_exp.add_argument("--channel", type=int, default=None)

    p_raw = sub.add_parser("raw", help="Wyślij surową komendę TIA-V110")
    p_raw.add_argument("raw_command", help="Treść komendy, np. 'help' lub 'tiRd'")

    return parser


def run_cli(argv=None, client: Optional[TDCClient] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    cli_client = client or TDCClient(args.url, ca_cert=args.ca_cert, verify_tls=args.verify_tls)

    username = args.user
    password = args.password
    if not cli_client.token:
        if not username:
            username = input("Login: ").strip()
        if password is None:
            password = getpass.getpass("Hasło: ")
        try:
            cli_client.login(username, password)
        except TDCClientError as exc:
            print(f"[Błąd logowania] {exc}", file=sys.stderr)
            return 1

    try:
        if not args.command:
            interactive_menu(cli_client)
            return 0

        cmd = args.command
        if cmd == "status":
            print_status(cli_client.status())
        elif cmd == "ports":
            for p in cli_client.ports().get("ports", []):
                print(f"{p['device']} — {p['description']}")
        elif cmd == "connect":
            print(cli_client.connect().get("message"))
        elif cmd == "disconnect":
            print(cli_client.disconnect().get("message"))
        elif cmd == "calib":
            print(cli_client.calibrate().get("message"))
        elif cmd == "configure-all":
            print(json.dumps(cli_client.configure_all(), indent=2, ensure_ascii=False))
        elif cmd == "start":
            res = cli_client.start(limit=args.limit, name=args.name, duration=args.duration)
            print(f"Sesja #{res['session']['id']} uruchomiona (folder: {res['session']['folder']}/)")
            if args.watch:
                watch_measurement(cli_client)
        elif cmd == "stop":
            print(cli_client.stop().get("message"))
        elif cmd == "channels":
            cli_client.update_config({"active_channels": args.channels})
            print(f"Ustawiono aktywne kanały: {args.channels}")
        elif cmd == "threshold":
            if args.value is None:
                res = cli_client.get_threshold(args.channel)
                print(f"CH{res['channel']} threshold = {res['value']} V")
            else:
                res = cli_client.set_threshold(args.channel, args.value)
                print(f"CH{args.channel} -> {res['value']} V ({res['message']})")
        elif cmd == "edge":
            res = cli_client.set_edge(args.channel, args.value)
            print(f"CH{args.channel} edge -> {res['value']} ({res['message']})")
        elif cmd == "refclk":
            if args.mode is None:
                print(f"RefClk = {cli_client.get_ref_clk()['mode']}")
            else:
                res = cli_client.set_ref_clk(args.mode)
                print(f"RefClk -> {res['mode']} ({res['message']})")
        elif cmd == "ip":
            if args.mode == "get":
                print(cli_client.get_ip()["message"])
            elif args.mode == "dhcp":
                print(cli_client.set_ip({"mode": "DHCP"})["message"])
            elif args.mode == "static":
                if len(args.params) != 4:
                    print("[Błąd] static wymaga 4 argumentów: ip mask gw dns", file=sys.stderr)
                    return 2
                ip, mask, gw, dns = args.params
                print(cli_client.set_ip({"mode": "Static", "ip": ip, "mask": mask, "gw": gw, "dns": dns})["message"])
        elif cmd == "config":
            patch: Dict[str, Any] = {}
            if args.port:
                patch["port"] = args.port
            if args.baudrate:
                patch["baudrate"] = args.baudrate
            if args.mode:
                patch["mode"] = args.mode
            if args.interval:
                patch["read_interval"] = args.interval
            if not patch:
                print("[Błąd] Podaj co najmniej jedną opcję do zmiany.", file=sys.stderr)
                return 2
            cli_client.update_config(patch)
            print("Zaktualizowano konfigurację.")
        elif cmd == "sessions":
            for s in cli_client.sessions(limit=args.limit).get("sessions", []):
                err_tag = f" | BŁĄD: {s['error_message']}" if s.get("error_message") else ""
                print(
                    f"#{s['id']} | {s['name']} | {s['username']} ({s['folder']}/) | "
                    f"ch={s['active_channels']} | n={s['sample_count']} | {s['status']}{err_tag}"
                )
        elif cmd == "export":
            csv_data = cli_client.export_csv(args.session_id, channel=args.channel)
            if args.output:
                with open(args.output, "w", encoding="utf-8", newline="") as f:
                    f.write(csv_data)
                print(f"Zapisano do {args.output}")
            else:
                print(csv_data)
        elif cmd == "raw":
            print(cli_client.raw(args.raw_command).get("response", ""))
        return 0
    except TDCClientError as exc:
        print(f"[Błąd] {exc}", file=sys.stderr)
        return 1
    finally:
        cli_client.logout()


if __name__ == "__main__":
    sys.exit(run_cli())
