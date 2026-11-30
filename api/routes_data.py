"""Endpointy danych pomiarowych: sesje (widoczne dla wszystkich), wykresy, pary A-B i eksport CSV."""

from __future__ import annotations

from flask import Blueprint, Response, current_app, jsonify, request

from core.auth import api_login_required
from core.parser import compute_detrended, compute_pair_differences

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


@data_bp.get("/sessions")
@api_login_required
def list_sessions():
    username = request.args.get("username") or None
    limit = int(request.args.get("limit", 100))
    sessions = _storage().list_sessions(username=username, limit=limit)
    return jsonify({"sessions": sessions}), 200


@data_bp.get("/sessions/<int:session_id>")
@api_login_required
def get_session(session_id: int):
    info = _storage().get_session(session_id)
    if not info:
        return jsonify({"error": "Nie znaleziono sesji pomiarowej."}), 404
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


@data_bp.get("/data/channel/<int:channel>")
@api_login_required
def get_channel_data(channel: int):
    session_id = _resolve_session_id()
    limit = int(request.args.get("limit", 500))
    start_time = request.args.get("start") or None
    end_time = request.args.get("end") or None
    detrend = request.args.get("detrend", "0").lower() in ("1", "true", "yes")
    period_ns = int(
        request.args.get(
            "period_ns",
            _controller().config_manager.get()["measurement"].get("detrend_period_ns", 1_000_000_000),
        )
    )

    if session_id is None:
        return jsonify({"channel": channel, "session_id": None, "unit": "ns", "data": []}), 200

    samples = _storage().get_channel_measurements(
        channel=channel,
        session_id=session_id,
        limit=limit,
        start_time=start_time,
        end_time=end_time,
        latest=True,
    )
    if detrend and samples:
        samples = compute_detrended(samples, period_ns=period_ns)

    return jsonify(
        {
            "channel": channel,
            "session_id": session_id,
            "unit": "ns",
            "detrend": detrend,
            "count": len(samples),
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
    start_time = request.args.get("start") or None
    end_time = request.args.get("end") or None
    subtract_mean = request.args.get("subtract_mean", "0").lower() in ("1", "true", "yes")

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
                "std_ns": None,
                "min_ns": None,
                "max_ns": None,
                "subtract_mean": subtract_mean,
            }
        ), 200

    samples_a = _storage().get_channel_measurements(
        channel=ch1, session_id=session_id, limit=limit, start_time=start_time, end_time=end_time
    )
    samples_b = _storage().get_channel_measurements(
        channel=ch2, session_id=session_id, limit=limit, start_time=start_time, end_time=end_time
    )

    result = compute_pair_differences(samples_a, samples_b, subtract_mean=subtract_mean)
    result.update({"input1": ch1, "input2": ch2, "session_id": session_id, "unit": "ns"})
    return jsonify(result), 200
