"""Autoryzacja użytkowników dla WWW (sesja cookie), API (Bearer token) oraz CLI (Bearer / HTTP Basic)."""

import base64
from functools import wraps
import secrets
import threading
from typing import Any, Callable, Dict, Optional

from flask import g, jsonify, redirect, request, session, url_for

from users import get_user, verify_credentials


class TokenStore:
    """Prosty, bezpieczny wątkowo magazyn tokenów API dla zalogowanych sesji."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tokens: Dict[str, str] = {}

    def issue(self, username: str) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens[token] = username
        return token

    def resolve(self, token: str) -> Optional[Dict[str, str]]:
        with self._lock:
            username = self._tokens.get(token)
        return get_user(username) if username else None

    def revoke(self, token: str) -> None:
        with self._lock:
            self._tokens.pop(token, None)


def authenticate_request(token_store: TokenStore) -> Optional[Dict[str, str]]:
    """
    Próbuje uwierzytelnić bieżące żądanie HTTP w kolejności:
    1. Nagłówek Authorization: Bearer <token>
    2. Nagłówek Authorization: Basic <base64(user:pass)>
    3. Sesja Flask (cookie po zalogowaniu przez formularz WWW)
    """
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        return token_store.resolve(token)

    if auth_header.startswith("Basic "):
        try:
            decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
            username, _, password = decoded.partition(":")
            return verify_credentials(username, password)
        except Exception:
            return None

    username = session.get("username")
    if username:
        return get_user(username)

    return None


def api_login_required(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Dekorator wymagający zalogowania dla endpointów API (zwraca 401 JSON)."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        if not getattr(g, "user", None):
            return jsonify({"error": "Wymagane zalogowanie (session, Bearer token lub Basic Auth)."}), 401
        return fn(*args, **kwargs)

    return wrapper


def web_login_required(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Dekorator wymagający zalogowania dla widoków HTML (przekierowuje na /login)."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        if not getattr(g, "user", None):
            return redirect(url_for("auth.login_page"))
        return fn(*args, **kwargs)

    return wrapper
