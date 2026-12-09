"""Endpointy REST API do sterowania fizycznym konwerterem TIA-V110."""

from functools import wraps
from flask import Blueprint, current_app, g, jsonify, request

from core.auth import api_login_required
from core.controller import DeviceBusyError

device_bp = Blueprint("device", __name__, url_prefix="/api")


def _controller():
    return current_app.config["TDC_CONTROLLER"]


def _handle_errors(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except DeviceBusyError as exc:
            return jsonify({"error": str(exc)}), 409
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except ConnectionError as exc:
            return jsonify({"error": str(exc)}), 503
        except Exception as exc:
            return jsonify({"error": f"Błąd wewnętrzny: {exc}"}), 500

    return wrapper


@device_bp.get("/status")
@api_login_required
@_handle_errors
def get_status():
    status = _controller().get_status()
    status["user"] = g.user
    return jsonify(status), 200


@device_bp.get("/device/ports")
@api_login_required
@_handle_errors
def list_ports():
    return jsonify({"ports": _controller().list_ports()}), 200


@device_bp.post("/device/connect")
@api_login_required
@_handle_errors
def connect_device():
    return jsonify({"message": "Połączono z urządzeniem.", "status": _controller().connect()}), 200


@device_bp.post("/device/disconnect")
@api_login_required
@_handle_errors
def disconnect_device():
    return jsonify({"message": "Rozłączono z urządzeniem.", "status": _controller().disconnect()}), 200


@device_bp.route("/device/config", methods=["GET", "PUT"])
@api_login_required
@_handle_errors
def device_config():
    ctrl = _controller()
    if request.method == "GET":
        return jsonify({"config": ctrl.config_manager.get()}), 200

    body = request.get_json(silent=True) or {}
    patch = {}
    if "device" in body and isinstance(body["device"], dict):
        patch["device"] = body["device"]
    if "measurement" in body and isinstance(body["measurement"], dict):
        patch["measurement"] = body["measurement"]
    if "active_channels" in body:
        patch.setdefault("measurement", {})["active_channels"] = body["active_channels"]
    if "port" in body:
        patch.setdefault("device", {})["port"] = body["port"]
    if "baudrate" in body:
        patch.setdefault("device", {})["baudrate"] = int(body["baudrate"])
    if "mode" in body and body["mode"] in ("serial", "mock"):
        patch.setdefault("device", {})["mode"] = body["mode"]
    if "read_interval" in body:
        patch.setdefault("measurement", {})["read_interval"] = float(body["read_interval"])
    if "detrend_period_ns" in body:
        patch.setdefault("measurement", {})["detrend_period_ns"] = int(body["detrend_period_ns"])
    if "data_cnt_command" in body and str(body["data_cnt_command"]).strip():
        patch.setdefault("device", {})["data_cnt_command"] = str(body["data_cnt_command"]).strip()

    if not patch:
        return jsonify({"error": "Brak parametrów do aktualizacji."}), 400

    new_cfg = ctrl.update_config(patch)
    return jsonify({"config": new_cfg, "status": ctrl.get_status()}), 200


@device_bp.get("/device/help")
@api_login_required
@_handle_errors
def device_help():
    return jsonify({"message": _controller().get_help()}), 200


@device_bp.post("/device/calibration")
@api_login_required
@_handle_errors
def device_calibration():
    return jsonify({"message": _controller().calibrate()}), 200


@device_bp.route("/device/ip", methods=["GET", "POST"])
@api_login_required
@_handle_errors
def device_ip():
    ctrl = _controller()
    if request.method == "GET":
        return jsonify({"message": ctrl.get_ip()}), 200

    body = request.get_json(silent=True) or {}
    mode = body.get("mode")
    resp = ctrl.set_ip(
        mode=mode,
        ip=body.get("ip", ""),
        mask=body.get("mask", ""),
        gw=body.get("gw", ""),
        dns=body.get("dns", ""),
    )
    return jsonify({"message": resp, "mode": mode}), 200


@device_bp.get("/device/thresholds")
@api_login_required
@_handle_errors
def get_all_thresholds():
    ctrl = _controller()
    refresh = request.args.get("refresh", "0").lower() in ("1", "true", "yes")
    if refresh:
        thresholds = ctrl.refresh_thresholds()
    else:
        thresholds = ctrl.config_manager.get()["measurement"]["thresholds"]
    return jsonify({"thresholds": thresholds}), 200


@device_bp.route("/device/thresholds/<int:channel>", methods=["GET", "PUT"])
@api_login_required
@_handle_errors
def threshold_item(channel: int):
    ctrl = _controller()
    if request.method == "GET":
        refresh = request.args.get("refresh", "1").lower() in ("1", "true", "yes")
        value = ctrl.get_threshold(channel, from_device=refresh)
        return jsonify({"channel": channel, "value": value}), 200

    body = request.get_json(silent=True) or {}
    if "value" not in body:
        return jsonify({"error": "Wymagane pole liczbowe 'value'."}), 400
    value = float(body["value"])
    msg = ctrl.set_threshold(channel, value)
    return jsonify({"message": msg, "channel": channel, "value": value}), 200


@device_bp.get("/device/edges")
@api_login_required
@_handle_errors
def get_all_edges():
    edges = _controller().config_manager.get()["measurement"]["edges"]
    return jsonify({"edges": edges}), 200


@device_bp.put("/device/edges/<int:channel>")
@api_login_required
@_handle_errors
def set_edge_item(channel: int):
    body = request.get_json(silent=True) or {}
    edge = body.get("value")
    if not edge:
        return jsonify({"error": "Wymagane pole 'value' ('r' lub 'f')."}), 400
    msg = _controller().set_edge(channel, edge)
    return jsonify({"message": msg, "channel": channel, "value": edge.lower()}), 200


@device_bp.route("/device/ref-clock", methods=["GET", "PUT"])
@api_login_required
@_handle_errors
def ref_clock_item():
    ctrl = _controller()
    if request.method == "GET":
        refresh = request.args.get("refresh", "0").lower() in ("1", "true", "yes")
        mode = ctrl.get_ref_clk(from_device=refresh)
        return jsonify({"mode": mode}), 200

    body = request.get_json(silent=True) or {}
    mode = body.get("mode")
    if not mode:
        return jsonify({"error": "Wymagane pole 'mode' ('int' lub 'ext')."}), 400
    msg = ctrl.set_ref_clk(mode)
    return jsonify({"message": msg, "mode": mode.lower()}), 200


@device_bp.put("/device/measurement/mode")
@api_login_required
@_handle_errors
def set_meas_mode():
    body = request.get_json(silent=True) or {}
    mode = body.get("mode", "TI")
    msg = _controller().set_measurement_mode(mode)
    return jsonify({"message": msg, "mode": mode.upper()}), 200


@device_bp.get("/device/measurement/count")
@api_login_required
@_handle_errors
def get_buffer_count():
    return jsonify({"count": _controller().get_data_count()}), 200


@device_bp.get("/device/measurement/ti")
@api_login_required
@_handle_errors
def read_ti():
    return jsonify({"message": _controller().read_ti()}), 200


@device_bp.post("/device/configure-all")
@api_login_required
@_handle_errors
def configure_all():
    result = _controller().configure_all()
    return jsonify({"message": "Urządzenie skonfigurowane.", "details": result}), 200


@device_bp.post("/device/measurement/start")
@api_login_required
@_handle_errors
def start_measurement():
    body = request.get_json(silent=True) or {}
    limit = int(body.get("limit", 0))
    name = body.get("name")
    duration = body.get("duration_seconds")
    if duration is None:
        duration = body.get("duration", 0)
    result = _controller().start_measurement(
        user=g.user,
        limit=limit,
        session_name=name,
        duration_seconds=duration,
    )
    return jsonify(result), 200


@device_bp.post("/device/measurement/stop")
@api_login_required
@_handle_errors
def stop_measurement():
    result = _controller().stop_measurement(requested_by=g.user["username"])
    return jsonify(result), 200


@device_bp.post("/device/raw")
@api_login_required
@_handle_errors
def raw_command():
    body = request.get_json(silent=True) or {}
    cmd = body.get("command", "")
    resp = _controller().send_raw_command(cmd)
    return jsonify({"command": cmd, "response": resp}), 200
