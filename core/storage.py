"""Warstwa zapisu danych: SQLite (WAL, sesje per użytkownik) oraz pliki TXT/CSV w folderze użytkownika."""

import csv
from datetime import datetime, timezone
from decimal import Decimal
import io
import json
import logging
import os
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional, TextIO

from core.parser import ParsedMeasurement, decimal_to_plain_str

logger = logging.getLogger(__name__)


def utc_now_iso() -> str:
    """Zwraca bieżący czas UTC w jednoznacznym formacie ISO-8601 z sufiksem Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class MeasurementStorage:
    """
    Zarządza bazą SQLite (w trybie WAL dla bezpiecznego współbieżnego dostępu)
    oraz zapisem plików TXT w indywidualnym folderze każdego użytkownika.
    """

    def __init__(
        self,
        output_dir: str = "wyniki_pomiarow",
        db_filename: str = "baza_lokalna.db",
        save_txt_files: bool = True,
    ):
        self.output_dir = output_dir
        self.save_txt_files = save_txt_files
        os.makedirs(self.output_dir, exist_ok=True)
        self.db_path = os.path.join(self.output_dir, db_filename)

        self._write_lock = threading.RLock()
        self._file_handles: Dict[int, Dict[int, Dict[str, TextIO]]] = {}
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_db(self) -> None:
        with self._write_lock:
            conn = self._connect()
            try:
                with conn:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS sessions (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            name TEXT NOT NULL,
                            username TEXT NOT NULL,
                            folder TEXT NOT NULL,
                            started_at TEXT NOT NULL,
                            stopped_at TEXT,
                            status TEXT NOT NULL,
                            sample_limit INTEGER DEFAULT 0,
                            duration_limit_s REAL DEFAULT 0,
                            active_channels TEXT NOT NULL,
                            config_snapshot TEXT,
                            sample_count INTEGER DEFAULT 0,
                            error_message TEXT,
                            error_log TEXT DEFAULT '[]'
                        )
                        """
                    )
                    # Automatyczna migracja starszych baz SQLite (dodaje brakujące kolumny bez utraty danych)
                    existing_cols = {
                        row["name"] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()
                    }
                    migrations = [
                        ("duration_limit_s", "REAL DEFAULT 0"),
                        ("error_message", "TEXT"),
                        ("error_log", "TEXT DEFAULT '[]'"),
                    ]
                    for col_name, col_def in migrations:
                        if col_name not in existing_cols:
                            conn.execute(f"ALTER TABLE sessions ADD COLUMN {col_name} {col_def}")
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS measurements (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                            timestamp TEXT NOT NULL,
                            channel INTEGER NOT NULL,
                            event_cnt INTEGER,
                            ts_cnt INTEGER,
                            ts_fine INTEGER,
                            overflow_count INTEGER DEFAULT 0,
                            raw_data TEXT NOT NULL,
                            parsed_value TEXT NOT NULL
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE INDEX IF NOT EXISTS idx_measurements_session_channel
                        ON measurements (session_id, channel, id)
                        """
                    )
            finally:
                conn.close()

    def get_user_folder(self, folder_name: str) -> str:
        """Zwraca (i tworzy w razie potrzeby) katalog pomiarów konkretnego użytkownika."""
        safe_name = os.path.basename(folder_name.strip()) or "default"
        user_dir = os.path.join(self.output_dir, safe_name)
        os.makedirs(user_dir, exist_ok=True)
        return user_dir

    def create_session(
        self,
        username: str,
        user_folder: str,
        active_channels: List[int],
        sample_limit: int = 0,
        duration_limit_s: float = 0.0,
        name: Optional[str] = None,
        config_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Tworzy nową sesję pomiarową w SQLite oraz pliki TXT w folderze użytkownika."""
        started_at = utc_now_iso()
        ts_label = datetime.now().strftime("%Y%m%d_%H%M%S")
        session_name = (name or "").strip() or f"Pomiar_{ts_label}"
        user_dir = self.get_user_folder(user_folder)

        with self._write_lock:
            conn = self._connect()
            try:
                with conn:
                    cur = conn.execute(
                        """
                        INSERT INTO sessions (
                            name, username, folder, started_at, status,
                            sample_limit, duration_limit_s, active_channels,
                            config_snapshot, sample_count, error_message, error_log
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, '[]')
                        """,
                        (
                            session_name,
                            username,
                            os.path.basename(user_dir),
                            started_at,
                            "running",
                            int(sample_limit),
                            float(duration_limit_s or 0.0),
                            json.dumps(active_channels),
                            json.dumps(config_snapshot or {}, ensure_ascii=False),
                        ),
                    )
                    session_id = int(cur.lastrowid)
            finally:
                conn.close()

            if self.save_txt_files:
                self._open_session_txt_files(session_id, user_dir, ts_label, active_channels)

        return self.get_session(session_id)

    def import_session_rows(
        self,
        username: str,
        folder: str,
        session_name: str,
        records: List[Dict[str, Any]],
        active_channels: List[int],
        source_info: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Tworzy nową zaimportowaną sesję pomiarową i zapisuje wszystkie próbki w jednej transakcji SQLite."""
        now_iso = utc_now_iso()
        user_dir = self.get_user_folder(folder or username)
        clean_name = (session_name or f"import_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}").strip()
        channels = sorted({int(ch) for ch in active_channels if 1 <= int(ch) <= 6}) or [1]

        rows = [
            (
                r.get("timestamp") or now_iso,
                int(r["channel"]),
                int(r.get("event_cnt", 0)),
                int(r.get("ts_cnt", 0)),
                int(r.get("ts_fine", 0)),
                int(r.get("overflow_count", 0)),
                str(r.get("raw_data", "")),
                str(r["parsed_value"]),
            )
            for r in records
        ]

        with self._write_lock:
            conn = self._connect()
            try:
                with conn:
                    cur = conn.execute(
                        """
                        INSERT INTO sessions (
                            name, username, folder, started_at, stopped_at, status,
                            sample_limit, duration_limit_s, active_channels,
                            config_snapshot, sample_count, error_message, error_log
                        ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, NULL, '[]')
                        """,
                        (
                            clean_name,
                            username,
                            os.path.basename(user_dir),
                            now_iso,
                            now_iso,
                            "imported",
                            json.dumps(channels),
                            json.dumps({"import": source_info or {}}, ensure_ascii=False),
                            len(rows),
                        ),
                    )
                    session_id = int(cur.lastrowid)
                    conn.executemany(
                        """
                        INSERT INTO measurements (
                            session_id, timestamp, channel, event_cnt,
                            ts_cnt, ts_fine, overflow_count, raw_data, parsed_value
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [(session_id, *row) for row in rows],
                    )
            finally:
                conn.close()

        return self.get_session(session_id)

    def _open_session_txt_files(
        self,
        session_id: int,
        user_dir: str,
        ts_label: str,
        channels: List[int],
    ) -> None:
        handles: Dict[int, Dict[str, TextIO]] = {}
        for ch in channels:
            raw_path = os.path.join(user_dir, f"sesja_{session_id}_{ts_label}_raw_ch{ch}.txt")
            parsed_path = os.path.join(user_dir, f"sesja_{session_id}_{ts_label}_przeliczone_ch{ch}.txt")
            try:
                f_raw = open(raw_path, "a", encoding="utf-8")
                f_parsed = open(parsed_path, "a", encoding="utf-8")
                f_raw.write(f"SUROWE DANE (HEX) - SESJA {session_id} - INPUT {ch}\n" + "-" * 50 + "\n")
                f_parsed.write(f"PRZELICZONA WARTOSC [ns] - SESJA {session_id} - INPUT {ch}\n" + "-" * 50 + "\n")
                f_raw.flush()
                f_parsed.flush()
                handles[ch] = {"raw": f_raw, "parsed": f_parsed}
            except OSError as exc:
                logger.error("[Storage] Błąd tworzenia plików TXT dla kanału %s: %s", ch, exc)
        self._file_handles[session_id] = handles

    def append_measurements(self, session_id: int, items: List[ParsedMeasurement]) -> int:
        """Zapisuje paczkę pomiarów do SQLite i plików TXT (atomowo i wydajnie)."""
        if not items:
            return 0

        now_iso = utc_now_iso()
        rows = [
            (
                session_id,
                now_iso,
                m.channel,
                m.event_cnt,
                m.ts_cnt,
                m.ts_fine,
                m.overflow_count,
                m.raw_hex,
                decimal_to_plain_str(m.parsed_value_ns),
            )
            for m in items
        ]

        with self._write_lock:
            last_exc = None
            for attempt in range(3):
                conn = self._connect()
                try:
                    with conn:
                        conn.executemany(
                            """
                            INSERT INTO measurements (
                                session_id, timestamp, channel, event_cnt,
                                ts_cnt, ts_fine, overflow_count, raw_data, parsed_value
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            rows,
                        )
                        conn.execute(
                            "UPDATE sessions SET sample_count = sample_count + ? WHERE id = ?",
                            (len(items), session_id),
                        )
                    last_exc = None
                    break
                except sqlite3.OperationalError as exc:
                    last_exc = exc
                    if "locked" in str(exc).lower() and attempt < 2:
                        time.sleep(0.05 * (attempt + 1))
                        continue
                    raise
                finally:
                    conn.close()
            if last_exc is not None:
                raise last_exc

            handles_for_session = self._file_handles.get(session_id, {})
            for m in items:
                ch_handles = handles_for_session.get(m.channel)
                if ch_handles:
                    try:
                        ch_handles["raw"].write(f"{m.raw_hex}\n")
                        ch_handles["parsed"].write(f"{m.parsed_value_ns:.6f}\n")
                    except OSError as exc:
                        logger.error("[Storage] Błąd zapisu TXT dla kanału %s: %s", m.channel, exc)

            for ch_handles in handles_for_session.values():
                try:
                    ch_handles["raw"].flush()
                    ch_handles["parsed"].flush()
                except OSError:
                    pass

        return len(items)

    def append_session_error(self, session_id: int, level: str, message: str) -> None:
        """Dopisuje wpis błędu lub ostrzeżenia (np. retry/reconnect) do trwałego logu sesji w SQLite."""
        entry = {
            "timestamp": utc_now_iso(),
            "level": level.upper(),
            "message": str(message),
        }
        with self._write_lock:
            conn = self._connect()
            try:
                with conn:
                    row = conn.execute("SELECT error_log FROM sessions WHERE id = ?", (session_id,)).fetchone()
                    if not row:
                        return
                    try:
                        log_list = json.loads(row["error_log"] or "[]")
                    except Exception:
                        log_list = []
                    log_list.append(entry)
                    # Zachowaj maksymalnie 200 ostatnich wpisów diagnostycznych na sesję
                    log_list = log_list[-200:]
                    if level.upper() == "ERROR":
                        conn.execute(
                            "UPDATE sessions SET error_message = ?, error_log = ? WHERE id = ?",
                            (str(message), json.dumps(log_list, ensure_ascii=False), session_id),
                        )
                    else:
                        conn.execute(
                            "UPDATE sessions SET error_log = ? WHERE id = ?",
                            (json.dumps(log_list, ensure_ascii=False), session_id),
                        )
            finally:
                conn.close()

    def finish_session(
        self,
        session_id: int,
        status: str = "stopped",
        error_message: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Zamyka sesję pomiarową (ustawia status, czas zakończenia i ew. błąd) oraz zamyka uchwyty TXT."""
        stopped_at = utc_now_iso()
        with self._write_lock:
            conn = self._connect()
            try:
                with conn:
                    if error_message is not None:
                        conn.execute(
                            "UPDATE sessions SET stopped_at = ?, status = ?, error_message = ? WHERE id = ?",
                            (stopped_at, status, str(error_message), session_id),
                        )
                    else:
                        conn.execute(
                            "UPDATE sessions SET stopped_at = ?, status = ? WHERE id = ?",
                            (stopped_at, status, session_id),
                        )
            finally:
                conn.close()

            handles = self._file_handles.pop(session_id, {})
            for ch_handles in handles.values():
                for fh in ch_handles.values():
                    try:
                        fh.close()
                    except OSError:
                        pass

        return self.get_session(session_id)

    def _row_to_session(self, row: sqlite3.Row) -> Dict[str, Any]:
        keys = row.keys()
        raw_log = row["error_log"] if "error_log" in keys else "[]"
        try:
            error_log = json.loads(raw_log or "[]")
        except Exception:
            error_log = []
        return {
            "id": row["id"],
            "name": row["name"],
            "username": row["username"],
            "folder": row["folder"],
            "folder_path": os.path.join(self.output_dir, row["folder"]),
            "started_at": row["started_at"],
            "stopped_at": row["stopped_at"],
            "status": row["status"],
            "sample_limit": row["sample_limit"],
            "duration_limit_s": float(row["duration_limit_s"] or 0.0) if "duration_limit_s" in keys else 0.0,
            "active_channels": json.loads(row["active_channels"] or "[]"),
            "config_snapshot": json.loads(row["config_snapshot"] or "{}"),
            "sample_count": row["sample_count"],
            "error_message": row["error_message"] if "error_message" in keys else None,
            "error_log": error_log,
            "error_count": len(error_log),
        }

    def recover_orphaned_sessions(
        self,
        reason: str = "Przerwano przez restart serwera lub utratę zasilania.",
    ) -> int:
        """
        Oznacza wszystkie niedomknięte sesje ze statusem 'running' (pozostałe po awarii
        lub restarcie serwera) jako 'error', z czytelnym wpisem w error_log.
        """
        stopped_at = utc_now_iso()
        with self._write_lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT id, error_log FROM sessions WHERE status = 'running'"
                ).fetchall()
                if not rows:
                    return 0
                with conn:
                    for row in rows:
                        try:
                            log_list = json.loads(row["error_log"] or "[]")
                        except Exception:
                            log_list = []
                        log_list.append(
                            {
                                "timestamp": stopped_at,
                                "level": "ERROR",
                                "message": reason,
                            }
                        )
                        conn.execute(
                            """
                            UPDATE sessions
                            SET status = 'error', stopped_at = ?, error_message = ?, error_log = ?
                            WHERE id = ?
                            """,
                            (stopped_at, reason, json.dumps(log_list[-200:], ensure_ascii=False), row["id"]),
                        )
                return len(rows)
            finally:
                conn.close()

    def get_session(self, session_id: int) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if not row:
                return None
            session = self._row_to_session(row)
            counts_rows = conn.execute(
                "SELECT channel, COUNT(*) AS cnt FROM measurements WHERE session_id = ? GROUP BY channel ORDER BY channel",
                (session_id,),
            ).fetchall()
            session["channel_counts"] = {str(r["channel"]): r["cnt"] for r in counts_rows}
            return session
        finally:
            conn.close()

    def list_sessions(
        self,
        username: Optional[str] = None,
        search: Optional[str] = None,
        status: Optional[str] = None,
        channel: Optional[int] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Zwraca listę sesji (najnowsze najpierw) z obsługą filtrów Archiwum."""
        conn = self._connect()
        try:
            where_clauses: List[str] = []
            params: List[Any] = []

            if username:
                where_clauses.append("username = ?")
                params.append(username)
            if search:
                where_clauses.append("(name LIKE ? OR username LIKE ? OR folder LIKE ?)")
                like_val = f"%{search.strip()}%"
                params.extend([like_val, like_val, like_val])
            if status:
                where_clauses.append("status = ?")
                params.append(status)
            if date_from:
                where_clauses.append("started_at >= ?")
                params.append(date_from if "T" in date_from else f"{date_from}T00:00:00Z")
            if date_to:
                where_clauses.append("started_at <= ?")
                params.append(date_to if "T" in date_to else f"{date_to}T23:59:59.999Z")

            where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
            # Jeśli filtrujemy po kanale (pole JSON), pobierz szerszy zakres i przefiltruj dokładnie w Pythonie
            sql_limit = max(limit * 5, 500) if channel is not None else limit
            params.append(sql_limit)

            rows = conn.execute(
                f"SELECT * FROM sessions {where_sql} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
            sessions = [self._row_to_session(r) for r in rows]

            if channel is not None:
                ch_int = int(channel)
                sessions = [s for s in sessions if ch_int in s["active_channels"]]

            return sessions[:limit]
        finally:
            conn.close()

    def list_session_txt_files(self, session_id: int) -> List[Dict[str, Any]]:
        """Zwraca listę oryginalnych plików TXT zapisanych dla sesji w folderze użytkownika."""
        info = self.get_session(session_id)
        if not info:
            return []
        user_dir = os.path.join(self.output_dir, info["folder"])
        if not os.path.isdir(user_dir):
            return []

        prefix = f"sesja_{session_id}_"
        files: List[Dict[str, Any]] = []
        for fname in sorted(os.listdir(user_dir)):
            if fname.startswith(prefix) and fname.endswith(".txt"):
                fpath = os.path.join(user_dir, fname)
                if os.path.isfile(fpath):
                    files.append(
                        {
                            "filename": fname,
                            "size_bytes": os.path.getsize(fpath),
                        }
                    )
        return files

    def get_session_txt_file_path(self, session_id: int, filename: str) -> Optional[str]:
        """Bezpiecznie rozwiązuje ścieżkę do pliku TXT danej sesji (ochrona przed path-traversal)."""
        if not filename or os.path.basename(filename) != filename:
            return None
        if not (filename.startswith(f"sesja_{session_id}_") and filename.endswith(".txt")):
            return None
        info = self.get_session(session_id)
        if not info:
            return None
        user_dir = os.path.abspath(os.path.join(self.output_dir, info["folder"]))
        candidate = os.path.abspath(os.path.join(user_dir, filename))
        if not candidate.startswith(user_dir + os.sep):
            return None
        return candidate if os.path.isfile(candidate) else None

    def get_latest_session_id(self) -> Optional[int]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT id FROM sessions ORDER BY id DESC LIMIT 1").fetchone()
            return int(row["id"]) if row else None
        finally:
            conn.close()

    def delete_session(self, session_id: int) -> bool:
        with self._write_lock:
            conn = self._connect()
            try:
                with conn:
                    cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
                    return cur.rowcount > 0
            finally:
                conn.close()

    def get_channel_measurements(
        self,
        channel: int,
        session_id: Optional[int] = None,
        limit: int = 500,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        latest: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        Zwraca pomiary dla wskazanego kanału w porządku chronologicznym (od najstarszego do najnowszego).
        Gdy `latest=True` i `limit > 0`, pobiera `limit` NAJNOWSZYCH próbek, a następnie zwraca je rosnąco.
        """
        conn = self._connect()
        try:
            where_clauses = ["channel = ?"]
            params: List[Any] = [channel]

            if session_id is not None:
                where_clauses.append("session_id = ?")
                params.append(session_id)
            if start_time:
                where_clauses.append("timestamp >= ?")
                params.append(start_time)
            if end_time:
                where_clauses.append("timestamp <= ?")
                params.append(end_time)

            where_sql = " AND ".join(where_clauses)
            if limit and limit > 0:
                if latest:
                    sql = f"""
                        SELECT * FROM (
                            SELECT id, session_id, timestamp, channel, event_cnt,
                                   ts_cnt, ts_fine, overflow_count, raw_data, parsed_value
                            FROM measurements
                            WHERE {where_sql}
                            ORDER BY id DESC
                            LIMIT ?
                        ) sub ORDER BY id ASC
                    """
                else:
                    sql = f"""
                        SELECT id, session_id, timestamp, channel, event_cnt,
                               ts_cnt, ts_fine, overflow_count, raw_data, parsed_value
                        FROM measurements
                        WHERE {where_sql}
                        ORDER BY id ASC
                        LIMIT ?
                    """
                params.append(limit)
            else:
                sql = f"""
                    SELECT id, session_id, timestamp, channel, event_cnt,
                           ts_cnt, ts_fine, overflow_count, raw_data, parsed_value
                    FROM measurements
                    WHERE {where_sql}
                    ORDER BY id ASC
                """

            rows = conn.execute(sql, params).fetchall()
            result = []
            for r in rows:
                val_str = r["parsed_value"]
                result.append(
                    {
                        "id": r["id"],
                        "session_id": r["session_id"],
                        "timestamp": r["timestamp"],
                        "channel": r["channel"],
                        "event_cnt": r["event_cnt"],
                        "ts_cnt": r["ts_cnt"],
                        "ts_fine": r["ts_fine"],
                        "overflow_count": r["overflow_count"],
                        "raw_hex": r["raw_data"],
                        "parsed_value": val_str,
                        "value_ns": float(Decimal(val_str)) if val_str else 0.0,
                    }
                )
            return result
        finally:
            conn.close()

    def export_session_csv(self, session_id: int, channel: Optional[int] = None) -> str:
        """Generuje zawartość pliku CSV dla wybranej sesji (opcjonalnie jednego kanału)."""
        conn = self._connect()
        try:
            if channel is not None:
                rows = conn.execute(
                    """
                    SELECT id, session_id, timestamp, channel, event_cnt, ts_cnt, ts_fine,
                           overflow_count, raw_data, parsed_value
                    FROM measurements
                    WHERE session_id = ? AND channel = ?
                    ORDER BY id ASC
                    """,
                    (session_id, channel),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, session_id, timestamp, channel, event_cnt, ts_cnt, ts_fine,
                           overflow_count, raw_data, parsed_value
                    FROM measurements
                    WHERE session_id = ?
                    ORDER BY id ASC
                    """,
                    (session_id,),
                ).fetchall()
        finally:
            conn.close()

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "id",
                "session_id",
                "timestamp_utc",
                "channel",
                "event_cnt",
                "ts_cnt",
                "ts_fine",
                "overflow_count",
                "raw_hex",
                "parsed_value_ns",
            ]
        )
        for r in rows:
            writer.writerow(
                [
                    r["id"],
                    r["session_id"],
                    r["timestamp"],
                    r["channel"],
                    r["event_cnt"],
                    r["ts_cnt"],
                    r["ts_fine"],
                    r["overflow_count"],
                    r["raw_data"],
                    r["parsed_value"],
                ]
            )
        return buf.getvalue()

    def close_all(self) -> None:
        """Bezpiecznie zamyka wszystkie otwarte pliki TXT (np. przy zamykaniu serwera)."""
        with self._write_lock:
            for session_id in list(self._file_handles.keys()):
                handles = self._file_handles.pop(session_id, {})
                for ch_handles in handles.values():
                    for fh in ch_handles.values():
                        try:
                            fh.close()
                        except OSError:
                            pass
