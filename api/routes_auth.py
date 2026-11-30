"""Endpointy autoryzacji dla WWW oraz zewnętrznego API / CLI."""

from flask import Blueprint, current_app, g, jsonify, redirect, render_template, request, session, url_for

from core.auth import api_login_required
from users import verify_credentials

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
def login_page():
    if request.method == "GET":
        if getattr(g, "user", None):
            return redirect(url_for("index"))
        return render_template("login.html", error=None)

    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    user = verify_credentials(username, password)
    if not user:
        return render_template("login.html", error="Nieprawidłowy login lub hasło."), 401

    session["username"] = user["username"]
    return redirect(url_for("index"))


@auth_bp.post("/logout")
def logout_web():
    session.pop("username", None)
    return redirect(url_for("auth.login_page"))


@auth_bp.post("/api/auth/login")
def api_login():
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    user = verify_credentials(username, password)
    if not user:
        return jsonify({"error": "Nieprawidłowy login lub hasło."}), 401

    token_store = current_app.config["TOKEN_STORE"]
    token = token_store.issue(user["username"])
    session["username"] = user["username"]
    return jsonify({"token": token, "user": user}), 200


@auth_bp.post("/api/auth/logout")
@api_login_required
def api_logout():
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        current_app.config["TOKEN_STORE"].revoke(token)
    session.pop("username", None)
    return jsonify({"message": "Wylogowano."}), 200


@auth_bp.get("/api/auth/me")
@api_login_required
def api_me():
    return jsonify({"user": g.user}), 200
