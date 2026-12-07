"""Narzędzie analityczne offline Matplotlib dla plików TXT oraz bazy SQLite (obsługuje sesje, ns i tryb bezokienkowy SSH)."""

from __future__ import annotations

import argparse
from decimal import Decimal
import os
import sqlite3
import sys

VALID_MPL_BACKENDS = {
    "agg", "cairo", "pdf", "pgf", "ps", "svg", "template",
    "tkagg", "tkcairo", "qtagg", "qtcairo", "qt5agg", "qt5cairo",
    "gtk3agg", "gtk3cairo", "gtk4agg", "gtk4cairo",
    "wx", "wxagg", "wxcairo", "macosx", "webagg", "nbagg",
}


def _configure_matplotlib_backend(output_path: str | None = None) -> tuple[bool, str | None]:
    """
    Zabezpiecza przed błędną zmienną środowiskową MPLBACKEND (np. 'ggplot')
    oraz środowiskiem Linux bez serwera X11/Wayland (SSH) lub bez pakietu python3-tk.
    Zwraca: (use_headless_png, warning_message).
    """
    warning = None
    env_backend = os.environ.get("MPLBACKEND", "").strip()
    if env_backend and env_backend.lower() not in VALID_MPL_BACKENDS:
        warning = (
            f"[Uwaga] Wykryto nieprawidłową zmienną środowiskową MPLBACKEND='{env_backend}' "
            f"(to nazwa stylu, nie backendu) — ignoruję ją."
        )
        os.environ.pop("MPLBACKEND", None)

    is_headless_linux = (
        sys.platform.startswith("linux")
        and not os.environ.get("DISPLAY")
        and not os.environ.get("WAYLAND_DISPLAY")
    )

    if output_path or is_headless_linux:
        os.environ["MPLBACKEND"] = "Agg"
        return True, warning

    # Jeśli na Linuxie brak tkinter/GUI, bezpiecznie przełącz na Agg (zapis do PNG)
    if sys.platform.startswith("linux") and not os.environ.get("MPLBACKEND"):
        try:
            import tkinter  # noqa: F401
        except Exception:
            os.environ["MPLBACKEND"] = "Agg"
            return True, warning or "[Uwaga] Brak pakietu python3-tk — zapisuję wykres do pliku PNG zamiast okna GUI."

    return False, warning


def wczytaj_dane(nazwa_pliku):
    """Wczytuje przeliczone wartości (w nanosekundach) z pliku tekstowego."""
    wartosci = []
    if not os.path.exists(nazwa_pliku):
        print(f"[Błąd] Plik '{nazwa_pliku}' nie istnieje.")
        return []

    try:
        with open(nazwa_pliku, "r", encoding="utf-8") as plik:
            for linia in plik:
                linia = linia.strip()
                if linia and not linia.startswith("PRZELICZONA") and not linia.startswith("-"):
                    try:
                        wartosci.append(Decimal(linia.replace(",", ".")))
                    except Exception:
                        continue
    except Exception as exc:
        print(f"[Błąd] Nie udało się odczytać pliku '{nazwa_pliku}': {exc}")

    return wartosci


def wczytaj_z_bazy(sciezka_db, kanal, limit=0, session_id=None):
    """Wczytuje najnowsze (zwracane chronologicznie) pomiary dla kanału z bazy SQLite."""
    wartosci = []
    if not os.path.exists(sciezka_db):
        print(f"[Błąd] Baza danych '{sciezka_db}' nie istnieje.")
        return []

    try:
        conn = sqlite3.connect(sciezka_db)
        cursor = conn.cursor()

        tables = {
            r[0] for r in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        if "measurements" in tables:
            if session_id is None:
                row = cursor.execute("SELECT id FROM sessions ORDER BY id DESC LIMIT 1").fetchone()
                session_id = row[0] if row else None

            if session_id is not None:
                if limit > 0:
                    query = """
                        SELECT parsed_value FROM (
                            SELECT id, parsed_value FROM measurements
                            WHERE session_id = ? AND channel = ?
                            ORDER BY id DESC LIMIT ?
                        ) sub ORDER BY id ASC
                    """
                    cursor.execute(query, (session_id, kanal, limit))
                else:
                    cursor.execute(
                        "SELECT parsed_value FROM measurements WHERE session_id = ? AND channel = ? ORDER BY id ASC",
                        (session_id, kanal),
                    )
            else:
                conn.close()
                return []
        elif "pomiary" in tables:
            if limit > 0:
                query = """
                    SELECT parsed_value FROM (
                        SELECT id, parsed_value FROM pomiary
                        WHERE channel = ?
                        ORDER BY id DESC LIMIT ?
                    ) sub ORDER BY id ASC
                """
                cursor.execute(query, (kanal, limit))
            else:
                cursor.execute(
                    "SELECT parsed_value FROM pomiary WHERE channel = ? ORDER BY id ASC",
                    (kanal,),
                )
        else:
            conn.close()
            return []

        for wiersz in cursor.fetchall():
            try:
                wartosci.append(Decimal(str(wiersz[0])))
            except Exception:
                continue

        conn.close()
    except Exception as exc:
        print(f"[Błąd bazy danych] Nie udało się pobrać danych z bazy: {exc}")

    return wartosci


def formatuj_wykres(ax, tytul, os_y_etykieta):
    ax.set_title(tytul, fontsize=13, fontweight="bold", pad=12)
    ax.set_ylabel(os_y_etykieta, fontsize=11, fontweight="bold")
    ax.grid(True, linestyle="--", alpha=0.6, color="gray")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)


def main():
    parser = argparse.ArgumentParser(
        description="Narzędzie Analityczne TDC (offline) — Porównywanie i wizualizacja danych [ns].",
        epilog="Przykład (Pliki): python wyniki.py -p1 plik_ch1.txt -p2 plik_ch2.txt\n"
               "Przykład (Baza):  python wyniki.py -c1 1 -c2 2 -l 500 [-s ID_SESJI] [-o wykres.png]",
    )

    grupa_pliki = parser.add_argument_group("Źródło: Pliki Tekstowe")
    grupa_pliki.add_argument("-p1", "--plik1", help="Ścieżka do pierwszego pliku")
    grupa_pliki.add_argument("-p2", "--plik2", help="Ścieżka do drugiego pliku")

    grupa_baza = parser.add_argument_group("Źródło: Baza Danych (SQLite)")
    grupa_baza.add_argument(
        "-db", "--baza", default="wyniki_pomiarow/baza_lokalna.db", help="Ścieżka do bazy SQLite"
    )
    grupa_baza.add_argument("-s", "--sesja", type=int, default=None, help="ID sesji (domyślnie: najnowsza)")
    grupa_baza.add_argument("-c1", "--kanal1", type=int, help="Numer kanału A")
    grupa_baza.add_argument("-c2", "--kanal2", type=int, help="Numer kanału B")
    grupa_baza.add_argument("-l", "--limit", type=int, default=0, help="Liczba ostatnich próbek (0 = wszystkie)")
    grupa_baza.add_argument(
        "--okres", type=int, default=1_000_000_000, help="Okres detrendingu w ns (domyślnie 1s = 1000000000 ns)"
    )
    parser.add_argument(
        "-o", "--output", default=None, help="Zapisz wykres do pliku PNG (automatyczne w trybie SSH/headless)"
    )

    args = parser.parse_args()

    if args.plik1 and args.plik2:
        dane1 = wczytaj_dane(args.plik1)
        dane2 = wczytaj_dane(args.plik2)
        etykieta1 = f"Plik ({os.path.basename(args.plik1)})"
        etykieta2 = f"Plik ({os.path.basename(args.plik2)})"
    elif args.kanal1 is not None and args.kanal2 is not None:
        dane1 = wczytaj_z_bazy(args.baza, args.kanal1, args.limit, args.sesja)
        dane2 = wczytaj_z_bazy(args.baza, args.kanal2, args.limit, args.sesja)
        etykieta1 = f"Baza (Kanał {args.kanal1})"
        etykieta2 = f"Baza (Kanał {args.kanal2})"
    else:
        print("[Błąd] Podaj ALBO dwa pliki (-p1, -p2), ALBO dwa kanały z bazy (-c1, -c2).")
        sys.exit(1)

    print(f"[Status] Wczytano: Zestaw A = {len(dane1)} próbek, Zestaw B = {len(dane2)} próbek")
    if not dane1 and not dane2:
        print("[Ostrzeżenie] Brak danych do wyświetlenia.")
        sys.exit(1)

    use_png, warning = _configure_matplotlib_backend(args.output)
    if warning:
        print(warning)

    import matplotlib.pyplot as plt
    import numpy as np

    try:
        plt.style.use("ggplot")
    except Exception:
        pass

    n_pairs = min(len(dane1), len(dane2))
    roznice = [float(dane1[i] - dane2[i]) for i in range(n_pairs)]

    okres = Decimal(args.okres)
    base1 = dane1[0] if dane1 else Decimal(0)
    base2 = dane2[0] if dane2 else Decimal(0)
    dane1_detrend = [float(w - (base1 + Decimal(i) * okres)) for i, w in enumerate(dane1)]
    dane2_detrend = [float(w - (base2 + Decimal(i) * okres)) for i, w in enumerate(dane2)]

    fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(15, 13))
    try:
        fig.canvas.manager.set_window_title("Analiza Danych TDC [ns]")
    except Exception:
        pass

    x1 = np.arange(1, len(dane1) + 1)
    x2 = np.arange(1, len(dane2) + 1)
    x_diff = np.arange(1, n_pairs + 1)

    # 1. Wartości surowe [ns]
    ax1.plot(x1, [float(v) for v in dane1], label=etykieta1, color="#1f77b4", marker="." if len(x1) <= 100 else None)
    ax1.plot(x2, [float(v) for v in dane2], label=etykieta2, color="#ff7f0e", marker="." if len(x2) <= 100 else None)
    formatuj_wykres(ax1, "1. Zestawienie Wartości Oryginalnych", "Czas [ns]")
    ax1.legend(loc="upper left")

    # 2. Różnica A - B [ns]
    if n_pairs > 0:
        srednia = float(np.mean(roznice))
        if n_pairs <= 60:
            kolory = ["#2ca02c" if r >= 0 else "#d62728" for r in roznice]
            ax2.bar(x_diff, roznice, color=kolory, edgecolor="black", linewidth=0.4)
        else:
            ax2.plot(x_diff, roznice, color="#2ca02c", linewidth=1.2)
        ax2.axhline(srednia, color="#38bdf8", linestyle="--", linewidth=1.4, label=f"Średnia = {srednia:.4f} ns")
        ax2.legend(loc="upper left")
    formatuj_wykres(ax2, "2. Różnica (Zestaw A − Zestaw B)", "Różnica [ns]")

    # 3. Detrending [ns]
    ax3.plot(x1, dane1_detrend, label=f"{etykieta1} (detrend)", color="#673AB7")
    ax3.plot(x2, dane2_detrend, label=f"{etykieta2} (detrend)", color="#00BCD4")
    ax3.axhline(0, color="black", linewidth=1.0)
    formatuj_wykres(ax3, f"3. Odchylenie po Detrendingu (okres = {args.okres} ns)", "Odchylenie [ns]")
    ax3.set_xlabel("Numer próbki", fontsize=11, fontweight="bold")
    ax3.legend(loc="upper left")

    plt.tight_layout(pad=2.5)
    if use_png:
        out_file = args.output or "wyniki_wykres.png"
        plt.savefig(out_file, dpi=150)
        print(f"[OK] Zapisano wykres do pliku: {os.path.abspath(out_file)}")
    else:
        plt.show()


if __name__ == "__main__":
    main()
