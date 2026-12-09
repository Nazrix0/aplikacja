"""Testy warstwy zapisu SQLite (WAL), folderów per użytkownik i eksportu TXT/CSV."""

from decimal import Decimal
import os

from core.parser import ParsedMeasurement
from core.storage import MeasurementStorage


def _make_sample(ch: int, ev: int, val: str) -> ParsedMeasurement:
    return ParsedMeasurement(
        channel=ch,
        event_cnt=ev,
        ts_cnt=ev * 100,
        ts_fine=0,
        overflow_count=0,
        parsed_value_ns=Decimal(val),
        raw_hex=f"{ch:02X} {ev:08X} {ev * 100:012X} 0000",
    )


def test_storage_per_user_folders_and_shared_visibility(tmp_path):
    storage = MeasurementStorage(output_dir=str(tmp_path), save_txt_files=True)
    try:
        s1 = storage.create_session("operator1", "operator1", [1, 2], sample_limit=10, name="seria_op1")
        storage.append_measurements(
            s1["id"],
            [
                _make_sample(1, 1, "1000000010.123456"),
                _make_sample(2, 1, "1000000000.000000"),
                _make_sample(1, 2, "2000000011.250000"),
            ],
        )
        storage.finish_session(s1["id"], status="completed")

        s2 = storage.create_session("operator2", "operator2", [1], sample_limit=0, name="seria_op2")
        storage.append_measurements(s2["id"], [_make_sample(1, 1, "500.5")])
        storage.finish_session(s2["id"], status="stopped")

        # Każdy użytkownik ma swój podkatalog z plikami TXT
        op1_dir = tmp_path / "operator1"
        op2_dir = tmp_path / "operator2"
        assert op1_dir.is_dir()
        assert op2_dir.is_dir()
        assert any(f.endswith("_przeliczone_ch1.txt") for f in os.listdir(op1_dir))
        assert any(f.endswith("_raw_ch2.txt") for f in os.listdir(op1_dir))
        assert any(f.endswith("_przeliczone_ch1.txt") for f in os.listdir(op2_dir))

        # Lista sesji widzi sesje obu użytkowników (najnowsze najpierw)
        all_sessions = storage.list_sessions()
        assert [s["id"] for s in all_sessions] == [s2["id"], s1["id"]]
        assert all_sessions[1]["sample_count"] == 3

        # Pobieranie ostatnich N próbek zwraca je chronologicznie
        ch1 = storage.get_channel_measurements(1, session_id=s1["id"], limit=1, latest=True)
        assert len(ch1) == 1
        assert Decimal(ch1[0]["parsed_value"]) == Decimal("2000000011.25")

        # Eksport CSV
        csv_text = storage.export_session_csv(s1["id"])
        assert "parsed_value_ns" in csv_text
        assert "1000000010.123456" in csv_text
        assert "2000000011.25" in csv_text

        # Usuwanie sesji
        assert storage.delete_session(s2["id"]) is True
        assert storage.get_session(s2["id"]) is None
    finally:
        storage.close_all()


def test_wyniki_reads_new_sqlite_schema_and_txt(tmp_path):
    from wyniki import wczytaj_dane, wczytaj_z_bazy

    storage = MeasurementStorage(output_dir=str(tmp_path), save_txt_files=True)
    try:
        sess = storage.create_session("operator1", "operator1", [1, 2], name="analiza")
        storage.append_measurements(
            sess["id"],
            [
                _make_sample(1, 1, "1000000005.500000"),
                _make_sample(1, 2, "2000000006.250000"),
                _make_sample(2, 1, "1000000000.000000"),
            ],
        )
        storage.finish_session(sess["id"], status="completed")

        ch1_db = wczytaj_z_bazy(storage.db_path, kanal=1, limit=1)
        assert ch1_db == [Decimal("2000000006.250000")]

        op1_dir = tmp_path / "operator1"
        parsed_file = next(op1_dir.glob("*_przeliczone_ch1.txt"))
        ch1_txt = wczytaj_dane(str(parsed_file))
        assert len(ch1_txt) == 2
        assert ch1_txt[0] == Decimal("1000000005.500000")
    finally:
        storage.close_all()


def test_wyniki_handles_invalid_mplbackend_env(monkeypatch):
    from wyniki import _configure_matplotlib_backend

    monkeypatch.setenv("MPLBACKEND", "ggplot")
    use_png, warning = _configure_matplotlib_backend(output_path="out.png")
    assert use_png is True
    assert warning is not None and "ggplot" in warning
    assert os.environ.get("MPLBACKEND") == "Agg"
