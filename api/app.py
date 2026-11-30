"""Fabryka aplikacji Flask: łączy backend sprzętowy, autoryzację, API i lokalną stronę WWW."""

from flask import Flask, g, render_template

from api.routes_auth import auth_bp
from api.routes_data import data_bp
from api.routes_device import device_bp
from core.auth import TokenStore, authenticate_request, web_login_required
from core.controller import TDCController
from core.storage import MeasurementStorage


def create_app(
    controller: TDCController,
    storage: MeasurementStorage,
    secret_key: str = "tdc-local-secret-change-me",
) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.secret_key = secret_key

    token_store = TokenStore()
    app.config["TDC_CONTROLLER"] = controller
    app.config["TDC_STORAGE"] = storage
    app.config["TOKEN_STORE"] = token_store

    @app.before_request
    def load_authenticated_user():
        g.user = authenticate_request(token_store)

    app.register_blueprint(auth_bp)
    app.register_blueprint(device_bp)
    app.register_blueprint(data_bp)

    @app.route("/")
    @web_login_required
    def index():
        status = controller.get_status()
        return render_template("index.html", user=g.user, status=status)

    return app
