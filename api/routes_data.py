"""Endpointy danych pomiarowych: sesje z filtrami Archiwum, wykresy, TIE/MTIE/TDEV i eksport."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Optional, Tuple

from flask import Blueprint, Response, current_app, g, jsonify, request, send_file

from core.auth import api_login_required
from core.importer import parse_uploaded_files
from core.metrics import compute_stability_bundle, export_stability_csv
from core.parser import (
    compute_detrended,
    compute_normalized_channel,
    compute_pair_differences,
    decimal_to_plain_str,
)
from users import list_usernames

data_bp = Blueprint("data", __name__, url_prefix="/api")


def _storage():
    return current_app.config["TDC_STORAGE"]


def _controller():
    return current_app.config["TDC_CONTROLLER"]


def _resolve_session_id() -> int | None:
    raw = request.args.get("session_id")
    if raw is not None and raw != "":
        if raw == "current":
            status = _controller().get_status()
            return status["current_session_id"] or _storage().get_latest_session_id()
        return int(raw)
    status = _controller().get_status()
    return status["current_session_id"] or _storage().get_latest_session_id()


def _resolve_time_window() -> Tuple[Optional[str], Optional[str]]:
    start_time = request.args.get("start") or None
    end_time = request.args.get("end") or None
    window_raw = request.args.get("window_sec")
    if not start_time and window_raw:
        try:
            sec = float(window_raw)
            if sec > 0:
                since = datetime.now(timezone.utc) - timedelta(seconds=sec)
                start_time = since.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        except ValueError:
            pass
    return start_time, end_time


@data_bp.get("/users")
@api_login_required
def get_users_list():
    """Zwraca listę nazw użytkowników (do filtrów w Archiwum)."""
    return jsonify({"users": list_usernames()}), 200


@data_bp.get("/sessions")
@api_login_required
def list_sessions():
    username = request.args.get("username") or None
    search = request.args.get("search") or None
    status = request.args.get("status") or None
    date_from = request.args.get("date_from") or None
    date_to = request.args.get("date_to") or None
    ch_raw = request.args.get("channel")
    channel = int(ch_raw) if (ch_raw and ch_raw.isdigit()) else None
    limit = int(request.args.get("limit", 100))

    sessions = _storage().list_sessions(
        username=username,
        search=search,
        status=status,
        channel=channel,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
    )
    return jsonify({"sessions": sessions}), 200


@data_bp.post("/sessions/import")
@api_login_required
def import_session():
    """Importuje dane z plików CSV, TXT (przeliczone ns) lub TXT (surowe HEX) jako nową sesję do pełnej analizy."""
    uploaded = [f for f in request.files.getlist("files") if f and f.filename]
    if not uploaded and "file" in request.files and request.files["file"].filename:
        uploaded = [request.files["file"]]
    if not uploaded:
        return jsonify({"error": "Wybierz co najmniej jeden plik (CSV lub TXT) do importu."}), 400

    session_name = (request.form.get("name") or "").strip()
    try:
        default_channel = int(request.form.get("default_channel", "1"))
    except ValueError:
        default_channel = 1
    default_channel = max(1, min(6, default_channel))

    files_payload = [(f.filename, f.read()) for f in uploaded]
    try:
        parsed = parse_uploaded_files(files_payload, default_channel=default_channel)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not session_name:
        base_name = uploaded[0].filename.rsplit(".", 1)[0]
        session_name = f"import_{base_name}"

    user = g.user
    session_info = _storage().import_session_rows(
        username=user["username"],
        folder=user.get("folder", user["username"]),
        session_name=session_name,
        records=parsed["records"],
        active_channels=parsed["channels"],
        source_info={"files": parsed["files"]},
    )
    return (
        jsonify(
            {
                "message": f"Zaimportowano {parsed['total_count']} próbek ({len(parsed['channels'])} kanał(y)).",
                "session": session_info,
                "imported_count": parsed["total_count"],
                "channels": parsed["channels"],
                "files": parsed["files"],
            }
        ),
        201,
    )


@data_bp.get("/sessions/<int:session_id>")
@api_login_required
def get_session(session_id: int):
    info = _storage().get_session(session_id)
    if not info:
        return jsonify({"error": "Nie znaleziono sesji pomiarowej."}), 404
    info["txt_files"] = _storage().list_session_txt_files(session_id)
    return jsonify({"session": info}), 200


@data_bp.delete("/sessions/<int:session_id>")
@api_login_required
def delete_session(session_id: int):
    status = _controller().get_status()
    if status["is_measuring"] and status["current_session_id"] == session_id:
        return jsonify({"error": "Nie można usunąć aktualnie trwającej sesji pomiarowej."}), 409
    deleted = _storage().delete_session(session_id)
    if not deleted:
        return jsonify({"error": "Nie znaleziono sesji."}), 404
    return jsonify({"message": f"Usunięto sesję #{session_id}."}), 200


@data_bp.get("/sessions/<int:session_id>/export")
@api_login_required
def export_session(session_id: int):
    info = _storage().get_session(session_id)
    if not info:
        return jsonify({"error": "Nie znaleziono sesji."}), 404
    ch_arg = request.args.get("channel")
    channel = int(ch_arg) if ch_arg else None
    csv_text = _storage().export_session_csv(session_id, channel=channel)
    suffix = f"_ch{channel}" if channel is not None else ""
    filename = f"sesja_{session_id}_{info['username']}{suffix}.csv"
    return Response(
        csv_text,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@data_bp.get("/sessions/<int:session_id>/files")
@api_login_required
def list_session_files(session_id: int):
    info = _storage().get_session(session_id)
    if not info:
        return jsonify({"error": "Nie znaleziono sesji."}), 404
    return jsonify({"session_id": session_id, "files": _storage().list_session_txt_files(session_id)}), 200


@data_bp.get("/sessions/<int:session_id>/files/<string:filename>")
@api_login_required
def download_session_file(session_id: int, filename: str):
    fpath = _storage().get_session_txt_file_path(session_id, filename)
    if not fpath:
        return jsonify({"error": "Nie znaleziono pliku TXT dla tej sesji."}), 404
    return send_file(fpath, as_attachment=True, download_name=filename, mimetype="text/plain; charset=utf-8")


@data_bp.get("/data/channel/<int:channel>")
@api_login_required
def get_channel_data(channel: int):
    session_id = _resolve_session_id()
    limit = int(request.args.get("limit", 500))
    start_time, end_time = _resolve_time_window()
    detrend = request.args.get("detrend", "0").lower() in ("1", "true", "yes")
    normalize = request.args.get("normalize", "0").lower() in ("1", "true", "yes")
    auto_slope = request.args.get("auto_slope", "0").lower() in ("1", "true", "yes")
    default_period = _controller().config_manager.get()["measurement"].get("detrend_period_ns", 1_000_000_000)
    period_sec_raw = (request.args.get("period_sec") or "").strip().replace(" ", "").replace(",", ".")
    period_raw = (request.args.get("period_ns") or str(default_period)).strip().replace(" ", "").replace(",", ".")
    try:
        if period_sec_raw:
            period_ns = Decimal(period_sec_raw) * Decimal("1000000000")
        else:
            period_ns = Decimal(period_raw)
        if period_ns <= 0:
            raise InvalidOperation
    except InvalidOperation:
        return jsonify({"error": f"Nieprawidłowy okres: '{period_sec_raw or period_raw}'."}), 400

    rate_raw = (request.args.get("rate_offset_ns") or "").strip().replace(" ", "").replace(",", ".")
    rate_offset_ns = Decimal("0")
    if rate_raw:
        try:
            rate_offset_ns = Decimal(rate_raw)
        except InvalidOperation:
            return jsonify({"error": f"Nieprawidłowy parametr rate_offset_ns: '{rate_raw}'."}), 400

    if session_id is None:
        return jsonify(
            {
                "channel": channel,
                "session_id": None,
                "unit": "ns",
                "detrend": detrend,
                "normalized": normalize,
                "count": 0,
                "data": [],
                "stats": None,
            }
        ), 200

    samples = _storage().get_channel_measurements(
        channel=channel,
        session_id=session_id,
        limit=limit,
        start_time=start_time,
        end_time=end_time,
        latest=True,
    )
    stats = None
    if normalize and samples:
        norm_res = compute_normalized_channel(
            samples,
            period_ns=period_ns,
            rate_offset_ns_per_period=rate_offset_ns,
            auto_fit_rate=auto_slope,
        )
        samples = norm_res["points"]
        stats = norm_res["stats"]
    elif detrend and samples:
        samples = compute_detrended(samples, period_ns=period_ns)

    return jsonify(
        {
            "channel": channel,
            "session_id": session_id,
            "unit": "ns",
            "detrend": detrend,
            "normalized": normalize,
            "period_ns": decimal_to_plain_str(period_ns),
            "count": len(samples),
            "stats": stats,
            "data": samples,
        }
    ), 200


@data_bp.get("/data/difference")
@api_login_required
def get_pair_difference():
    try:
        ch1 = int(request.args.get("input1", "1"))
        ch2 = int(request.args.get("input2", "2"))
    except ValueError:
        return jsonify({"error": "Parametry input1 i input2 muszą być liczbami całkowitymi."}), 400

    session_id = _resolve_session_id()
    limit = int(request.args.get("limit", 500))
    start_time, end_time = _resolve_time_window()
    subtract_mean = request.args.get("subtract_mean", "0").lower() in ("1", "true", "yes")
    offset_raw = (request.args.get("offset_ns") or "").strip().replace(" ", "").replace(",", ".")
    offset_dec = Decimal("0")
    if offset_raw:
        try:
            offset_dec = Decimal(offset_raw)
        except InvalidOperation:
            return jsonify({"error": f"Nieprawidłowa wartość offset_ns: '{offset_raw}'."}), 400

    if session_id is None:
        return jsonify(
            {
                "input1": ch1,
                "input2": ch2,
                "session_id": None,
                "unit": "ns",
                "points": [],
                "count": 0,
                "mean_ns": None,
                "mean_float": None,
                "std_ns": None,
                "min_ns": None,
                "max_ns": None,
                "subtract_mean": subtract_mean,
                "offset_ns": str(offset_dec),
            }
        ), 200

    samples_a = _storage().get_channel_measurements(
        channel=ch1, session_id=session_id, limit=limit, start_time=start_time, end_time=end_time
    )
    samples_b = _storage().get_channel_measurements(
        channel=ch2, session_id=session_id, limit=limit, start_time=start_time, end_time=end_time
    )

    result = compute_pair_differences(
        samples_a,
        samples_b,
        subtract_mean=subtract_mean,
        offset_ns=offset_dec,
    )
    result.update({"input1": ch1, "input2": ch2, "session_id": session_id, "unit": "ns"})
    return jsonify(result), 200


def _compute_stability_from_request():
    mode = (request.args.get("mode") or "pair").lower()
    if mode not in ("pair", "channel"):
        raise ValueError("Parametr 'mode' musi być równy 'pair' lub 'channel'.")

    ch1 = int(request.args.get("input1", "1"))
    ch2 = int(request.args.get("input2", "2")) if mode == "pair" else None
    session_id = _resolve_session_id()
    limit = int(request.args.get("limit", 500))
    start_time, end_time = _resolve_time_window()
    remove_drift = request.args.get("remove_drift", "0").lower() in ("1", "true", "yes")
    grid = (request.args.get("grid") or "log").lower()
    if grid not in ("log", "octave", "decade"):
        grid = "log"
    mask_name = (request.args.get("mask") or "none").lower()

    tau0_raw = (request.args.get("tau0") or "auto").strip().lower()
    tau0_val: Optional[float] = None
    if tau0_raw and tau0_raw != "auto":
        tau0_val = float(tau0_raw)
        if tau0_val <= 0:
            raise ValueError("Parametr 'tau0' musi być liczbą dodatnią lub 'auto'.")

    if session_id is None:
        bundle = compute_stability_bundle([], [] if mode == "pair" else None, tau0=tau0_val, remove_drift=remove_drift, grid=grid, mask_name=mask_name)
    else:
        samples_a = _storage().get_channel_measurements(
            channel=ch1, session_id=session_id, limit=limit, start_time=start_time, end_time=end_time
        )
        samples_b = (
            _storage().get_channel_measurements(
                channel=ch2, session_id=session_id, limit=limit, start_time=start_time, end_time=end_time
            )
            if ch2 is not None
            else None
        )
        bundle = compute_stability_bundle(
            samples_a,
            samples_b,
            tau0=tau0_val,
            remove_drift=remove_drift,
            grid=grid,
            mask_name=mask_name,
        )

    bundle.update(
        {
            "mode": mode,
            "input1": ch1,
            "input2": ch2,
            "session_id": session_id,
            "tau0_mode": "auto" if tau0_val is None else "manual",
        }
    )
    return bundle


@data_bp.get("/data/stability")
@api_login_required
def get_stability_metrics():
    """Zwraca obliczenia TIE, MTIE, TDEV oraz opcjonalną maskę ITU-T."""
    try:
        bundle = _compute_stability_from_request()
        return jsonify(bundle), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@data_bp.get("/data/stability/export")
@api_login_required
def export_stability_metrics():
    """Pobiera wyniki TIE lub MTIE/TDEV jako plik CSV."""
    try:
        bundle = _compute_stability_from_request()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    section = (request.args.get("section") or "mtie_tdev").lower()
    if section not in ("tie", "mtie_tdev"):
        section = "mtie_tdev"

    csv_text = export_stability_csv(bundle, section=section)
    sid = bundle.get("session_id") or "latest"
    label = f"ch{bundle['input1']}_ch{bundle['input2']}" if bundle["mode"] == "pair" else f"ch{bundle['input1']}"
    filename = f"sesja_{sid}_{section}_{label}.csv"
    return Response(
        csv_text,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
