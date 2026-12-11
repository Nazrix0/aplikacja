"""Endpointy autoryzacji dla WWW oraz zewnętrznego API / CLI (z limitem prób i wygasaniem tokenów)."""

import time

from flask import Blueprint, current_app, g, jsonify, make_response, redirect, render_template, request, session, url_for

from core.auth import api_login_required, get_client_ip
from users import verify_credentials

auth_bp = Blueprint("auth", __name__)


def _start_web_session(username: str, ttl_seconds: float) -> None:
    session.clear()
    session.permanent = True
    session["username"] = username
    session["expires_at"] = time.time() + float(ttl_seconds)


@auth_bp.route("/login", methods=["GET", "POST"])
def login_page():
    if request.method == "GET":
        if getattr(g, "user", None):
            return redirect(url_for("index"))
        return render_template("login.html", error=None)

    rate_limiter = current_app.config["LOGIN_RATE_LIMITER"]
    token_store = current_app.config["TOKEN_STORE"]
    client_ip = get_client_ip()

    blocked, retry_after = rate_limiter.is_blocked(client_ip)
    if blocked:
        msg = (
            f"Zbyt wiele nieudanych prób logowania (limit: {rate_limiter.max_attempts}). "
            f"Spróbuj ponownie za {retry_after} s."
        )
        resp = make_response(render_template("login.html", error=msg), 429)
        resp.headers["Retry-After"] = str(retry_after)
        return resp

    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    user = verify_credentials(username, password)
    if not user:
        now_locked, retry_after, remaining = rate_limiter.record_failure(client_ip)
        if now_locked:
            msg = (
                f"Przekroczono limit {rate_limiter.max_attempts} nieudanych prób logowania. "
                f"Konto tymczasowo zablokowane na {retry_after} s."
            )
            resp = make_response(render_template("login.html", error=msg), 429)
            resp.headers["Retry-After"] = str(retry_after)
            return resp
        msg = f"Nieprawidłowy login lub hasło (pozostało prób: {remaining})."
        return render_template("login.html", error=msg), 401

    rate_limiter.record_success(client_ip)
    _start_web_session(user["username"], token_store.ttl_seconds)
    return redirect(url_for("index"))


@auth_bp.post("/logout")
def logout_web():
    session.clear()
    return redirect(url_for("auth.login_page"))


@auth_bp.post("/api/auth/login")
def api_login():
    rate_limiter = current_app.config["LOGIN_RATE_LIMITER"]
    token_store = current_app.config["TOKEN_STORE"]
    client_ip = get_client_ip()

    blocked, retry_after = rate_limiter.is_blocked(client_ip)
    if blocked:
        resp = jsonify(
            {
                "error": (
                    f"Zbyt wiele nieudanych prób logowania (limit: {rate_limiter.max_attempts}). "
                    f"Spróbuj ponownie za {retry_after} s."
                ),
                "retry_after_seconds": retry_after,
            }
        )
        resp.status_code = 429
        resp.headers["Retry-After"] = str(retry_after)
        return resp

    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    user = verify_credentials(username, password)
    if not user:
        now_locked, retry_after, remaining = rate_limiter.record_failure(client_ip)
        if now_locked:
            resp = jsonify(
                {
                    "error": (
                        f"Przekroczono limit {rate_limiter.max_attempts} nieudanych prób logowania. "
                        f"Spróbuj ponownie za {retry_after} s."
                    ),
                    "retry_after_seconds": retry_after,
                    "remaining_attempts": 0,
                }
            )
            resp.status_code = 429
            resp.headers["Retry-After"] = str(retry_after)
            return resp
        return (
            jsonify(
                {
                    "error": f"Nieprawidłowy login lub hasło (pozostało prób: {remaining}).",
                    "remaining_attempts": remaining,
                }
            ),
            401,
        )

    rate_limiter.record_success(client_ip)
    issued = token_store.issue_with_meta(user["username"])
    _start_web_session(user["username"], token_store.ttl_seconds)
    return (
        jsonify(
            {
                "token": issued["token"],
                "expires_in_seconds": issued["expires_in_seconds"],
                "expires_at": issued["expires_at"],
                "user": user,
            }
        ),
        200,
    )


@auth_bp.post("/api/auth/logout")
@api_login_required
def api_logout():
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        current_app.config["TOKEN_STORE"].revoke(token)
    session.clear()
    return jsonify({"message": "Wylogowano."}), 200


@auth_bp.get("/api/auth/me")
@api_login_required
def api_me():
    return jsonify({"user": g.user}), 200
