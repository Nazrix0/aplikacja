# ⏱️ System Sterowania TDC — PIK Time Systems TIA-V110

Aplikacja sprzętowa do sterowania konwerterem czasu **TIA-V110** po porcie szeregowym (Serial/USB) z trzema spójnymi sposobami obsługi opartymi o **jeden wspólny backend sprzętowy**:

1. **Lokalnie / przez SSH (`cli.py`)** — interaktywne menu w terminalu oraz jednolinijkowe komendy CLI.
2. **Przez stronę WWW (`http://<adres>:5000`)** — panel sterowania i interaktywne wykresy działające **w 100% offline** (bez zewnętrznych bibliotek CDN).
3. **Przez zewnętrzne API (HTTP/JSON po VPN)** — pełny zestaw endpointów REST z uwierzytelnianiem tokenem Bearer lub HTTP Basic Auth.

---

## 🛠️ Instalacja (Online, Offline oraz Usługa Systemowa)

### Windows
- **Z internetem:** uruchom `install.bat` (wykrywa `py -3` / `python`, tworzy `venv`, instaluje pakiety, tworzy foldery użytkowników, uruchamia weryfikację `pytest` i opcjonalnie konfiguruje autostart w Harmonogramie Zadań).
- **W 100% OFFLINE (bez internetu):**
  1. Na komputerze z internetem uruchom `prepare_offline.bat` — pobierze wszystkie pakiety do katalogu `wheels\`.
  2. Skopiuj cały folder projektu (z `wheels\`) na maszynę docelową i uruchom `install.bat` — automatycznie wykryje `wheels\` i zainstaluje pakiety bez dostępu do sieci.

### Linux (Ubuntu / Debian / Fedora / Arch)
```bash
chmod +x install.sh
./install.sh
```
- Instalator automatycznie:
  - sprawdza Pythona 3.8+ i `venv` (oraz dodaje użytkownika do grupy `dialout`/`uucp`),
  - instaluje pakiety z internetu **albo w 100% offline** jeśli istnieje folder `wheels/` (przygotowany wcześniej przez `./prepare_offline.sh`),
  - dostosowuje domyślny port z `COM14` na wykryty port USB / `auto` oraz zakłada foldery użytkowników,
  - uruchamia pełną **weryfikację po instalacji (`pytest`)**,
  - **wykrywa `systemd`** i proponuje automatyczną instalację oraz włączenie usługi `tdc-server.service` (można też wywołać wprost `./install.sh --service` albo później `./install_service.sh`).

---

## 🚀 Uruchomienie (bez ręcznego `activate`)

### Skrypty startowe
- **Windows:**
  - `start.bat` — uruchamia serwer sprzętowy (`server.py`)
  - `start.bat --mock` — uruchamia serwer w trybie symulatora bez sprzętu
  - `cli.bat` — uruchamia menu / komendy CLI (np. `cli.bat -u operator1 -p tdc-password-1 status`)
- **Linux:**
  - `./start.sh` / `./start.sh --mock`
  - `./cli.sh` (np. `./cli.sh -u operator1 -p tdc-password-1 status`)
  - Usługa w tle: `sudo systemctl status tdc-server` / `sudo journalctl -u tdc-server -f`

*(Oczywiście nadal można też aktywować `venv` ręcznie i uruchamiać `python server.py` / `python cli.py`).*

---

## 👤 Konta użytkowników

Konta (3 użytkowników z pełnymi uprawnieniami) są zdefiniowane w osobnym pliku **`users.py`**.
- Każdy użytkownik zapisuje swoje pliki pomiarowe (TXT) we własnym podkatalogu `wyniki_pomiarow/<folder>/`.
- Wszyscy zalogowani użytkownicy widzą wszystkie sesje pomiarowe w bazie SQLite, widzą kto aktualnie wykonuje pomiar i mogą go zatrzymać.

Domyślne konta w `users.py` (zmień hasła przed wdrożeniem):
- `operator1` / `tdc-password-1`
- `operator2` / `tdc-password-2`
- `operator3` / `tdc-password-3`

---

## 🚀 Uruchomienie

Aktywuj środowisko:
- Windows: `venv\Scripts\activate`
- Linux: `source venv/bin/activate`

### 1. Uruchomienie backendu sprzętowego (jedyny proces otwierający port Serial)
```bash
python server.py
```
Uruchomienie w trybie **symulatora TIA-V110** (do testów bez fizycznie podłączonego urządzenia):
```bash
python server.py --mock
```

### 2. Sterowanie przez stronę WWW (100% offline)
Otwórz w przeglądarce: `http://<IP_komputera>:5000` (lub `http://127.0.0.1:5000`) i zaloguj się kontem z `users.py`.

Panel podzielony jest na 4 przejrzyste zakładki:
- **Główny** — start/stop bieżącego pomiaru, odczyt na żywo z pełną precyzją `Decimal` oraz wykresy bieżącego zakresu (okno czasowe i limit próbek): **Różnice par (A − B)**, **Kanały / Detrending**, **TIE**, **MTIE (log-log)**, **TDEV (log-log)** z opcjonalnymi maskami ITU-T (**PRC G.811**, **PRTC-A**, **PRTC-B**), eksportem wykresu do **PNG** i tabeli wyników do **CSV**.
- **Ustawienia** — konfiguracja portu `COM`/USB (`auto`), baudrate, trybu `Serial / Mock`, komendy `dataCnt`, aktywnych kanałów (1–6, domyślnie `[1, 2]`), progów (`setThresh` / `getThresh`), zboczy (`edge r/f`), zegara `int/ext`, kalibracji (`calib`), trybu `measModeTI` i sieci `IP` urządzenia.
- **Archiwum** — filtrowanie zapisanych sesji (użytkownik, nazwa, status, kanał, daty), podgląd wszystkich wykresów wybranej sesji bezpośrednio na ekranie oraz pobieranie plików **CSV**, oryginalnych **TXT** z folderu użytkownika i wyników TIE/MTIE/TDEV.
- **Pomoc** — skrócona instrukcja, opis metryk TIE/MTIE/TDEV, przykłady `cli`/`curl` oraz konsola surowych komend TIA-V110 (`help`, `tiRd`, `dataCnt`).

### 3. Sterowanie z terminala / przez SSH (`cli.py`)
Tryb interaktywnego menu:
```bash
python cli.py
```
Przykłady komend jednolinijkowych (dane logowania można przekazać flagami `-u/-p` albo zmiennymi `TDC_USER`, `TDC_PASS`, `TDC_URL`):
```bash
python cli.py -u operator1 -p tdc-password-1 status
python cli.py -u operator1 -p tdc-password-1 channels 1 2
python cli.py -u operator1 -p tdc-password-1 threshold 1 0.8
python cli.py -u operator1 -p tdc-password-1 edge 1 r
python cli.py -u operator1 -p tdc-password-1 refclk int
python cli.py -u operator1 -p tdc-password-1 calib
python cli.py -u operator1 -p tdc-password-1 start --limit 100 --name "test_1pps" --watch
python cli.py -u operator1 -p tdc-password-1 stop
python cli.py -u operator1 -p tdc-password-1 sessions
python cli.py -u operator1 -p tdc-password-1 export 1 -o sesja1.csv
```

### 4. Zewnętrzne API (przykłady `curl`)
Logowanie i pobranie tokenu Bearer (lub użycie `-u user:pass` z HTTP Basic Auth):
```bash
curl -X POST http://127.0.0.1:5000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"operator1","password":"tdc-password-1"}'

curl -u operator1:tdc-password-1 http://127.0.0.1:5000/api/status
curl -u operator1:tdc-password-1 -X POST http://127.0.0.1:5000/api/device/measurement/start \
  -H "Content-Type: application/json" -d '{"limit": 50, "name": "api_run"}'
curl -u operator1:tdc-password-1 "http://127.0.0.1:5000/api/data/difference?input1=1&input2=2&subtract_mean=1"
```

### 5. Offline analiza w Matplotlib (`wyniki.py`)
```bash
python wyniki.py -c1 1 -c2 2 -l 500
python wyniki.py -p1 wyniki_pomiarow/operator1/plik_ch1.txt -p2 wyniki_pomiarow/operator1/plik_ch2.txt
```

---

## 🧪 Testy automatyczne

```bash
pytest -v
```

---

## 📂 Struktura projektu

```text
.
├── config.json              # Konfiguracja portu Serial, 6 kanałów (aktywne [1,2]), progów, zboczy, serwera
├── users.py                 # Osobny plik z 3 kontami użytkowników i ich folderami na pomiary
├── server.py                # Główny backend sprzętowy (Serial/Mock + REST API + strona WWW)
├── cli.py                   # Klient CLI pod terminal i SSH
├── wyniki.py                # Skrypt analityczny Matplotlib offline (ns)
├── core/
│   ├── config.py            # Thread-safe menedżer config.json
│   ├── command_patterns.py  # Wzorce odpowiedzi komend TIA-V110
│   ├── device.py            # Obsługa portu szeregowego SerialTDCDevice (RLock, pełny zestaw komend)
│   ├── simulator.py         # Symulator TIA-V110 do pracy i testów bez sprzętu
│   ├── parser.py            # Parser ramek HEX (Decimal ns, overflow 42-bit, pary A-B, detrending)
│   ├── storage.py           # SQLite (WAL, sesje) + pliki TXT per użytkownik + eksport CSV
│   ├── controller.py        # Centralny kontroler stanu i wątek pomiarowy z blokadami
│   └── auth.py              # Uwierzytelnianie (sesje WWW, Bearer token, HTTP Basic)
├── api/
│   ├── app.py               # Fabryka aplikacji Flask
│   ├── routes_auth.py       # Logowanie / wylogowanie
│   ├── routes_device.py     # Endpointy sterowania TIA-V110
│   ├── routes_data.py       # Sesje, dane kanałów, różnice par, eksport CSV
│   ├── templates/           # login.html, index.html (100% offline)
│   └── static/              # style.css, chart.js (Canvas offline), app.js
└── tests/                   # Testy jednostkowe i integracyjne (pytest)
```
