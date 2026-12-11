"""Fabryka aplikacji Flask: łączy backend sprzętowy, autoryzację (TTL + limit prób), API i lokalną stronę WWW."""

from datetime import timedelta

from flask import Flask, g, render_template

from api.routes_auth import auth_bp
from api.routes_data import data_bp
from api.routes_device import device_bp
from core.auth import (
    DEFAULT_LOGIN_LOCKOUT_SECONDS,
    DEFAULT_LOGIN_MAX_ATTEMPTS,
    DEFAULT_TOKEN_TTL_SECONDS,
    LoginRateLimiter,
    TokenStore,
    authenticate_request,
    web_login_required,
)
from core.controller import TDCController
from core.storage import MeasurementStorage


def create_app(
    controller: TDCController,
    storage: MeasurementStorage,
    secret_key: str = "tdc-local-secret-change-me",
    token_ttl_seconds: float = DEFAULT_TOKEN_TTL_SECONDS,
    login_max_attempts: int = DEFAULT_LOGIN_MAX_ATTEMPTS,
    login_lockout_seconds: float = DEFAULT_LOGIN_LOCKOUT_SECONDS,
    tls_enabled: bool = False,
) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.secret_key = secret_key

    ttl = float(token_ttl_seconds) if token_ttl_seconds and token_ttl_seconds > 0 else float(DEFAULT_TOKEN_TTL_SECONDS)
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = bool(tls_enabled)
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(seconds=ttl)

    token_store = TokenStore(ttl_seconds=ttl)
    rate_limiter = LoginRateLimiter(
        max_attempts=login_max_attempts,
        lockout_seconds=login_lockout_seconds,
    )
    app.config["TDC_CONTROLLER"] = controller
    app.config["TDC_STORAGE"] = storage
    app.config["TOKEN_STORE"] = token_store
    app.config["LOGIN_RATE_LIMITER"] = rate_limiter
    app.config["TLS_ENABLED"] = bool(tls_enabled)

    @app.before_request
    def load_authenticated_user():
        g.user = authenticate_request(token_store, rate_limiter=rate_limiter)

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        if tls_enabled:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    app.register_blueprint(auth_bp)
    app.register_blueprint(device_bp)
    app.register_blueprint(data_bp)

    @app.route("/")
    @web_login_required
    def index():
        status = controller.get_status()
        return render_template("index.html", user=g.user, status=status)

    return app
