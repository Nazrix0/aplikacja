"""Autoryzacja użytkowników dla WWW (sesja cookie), API (Bearer token z TTL) oraz CLI (Bearer / Basic) z limitem prób logowania."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from functools import wraps
import math
import secrets
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from flask import g, jsonify, redirect, request, session, url_for

from users import get_user, verify_credentials

DEFAULT_TOKEN_TTL_SECONDS = 12 * 3600  # 12 godzin
DEFAULT_LOGIN_MAX_ATTEMPTS = 5
DEFAULT_LOGIN_LOCKOUT_SECONDS = 300    # 5 minut blokady po 5 nieudanych próbach
DEFAULT_LOGIN_WINDOW_SECONDS = 900     # okno zliczania prób: 15 minut


class TokenStore:
    """Bezpieczny wątkowo magazyn tokenów API z automatycznym czasem wygasania (TTL)."""

    def __init__(self, ttl_seconds: float = DEFAULT_TOKEN_TTL_SECONDS) -> None:
        self.ttl_seconds = float(ttl_seconds) if ttl_seconds and ttl_seconds > 0 else float(DEFAULT_TOKEN_TTL_SECONDS)
        self._lock = threading.RLock()
        self._tokens: Dict[str, Dict[str, Any]] = {}

    def _prune_expired_locked(self, now_mono: float) -> None:
        expired = [tok for tok, meta in self._tokens.items() if now_mono >= meta["expires_mono"]]
        for tok in expired:
            self._tokens.pop(tok, None)

    def issue_with_meta(self, username: str) -> Dict[str, Any]:
        token = secrets.token_urlsafe(32)
        now_mono = time.monotonic()
        expires_mono = now_mono + self.ttl_seconds
        expires_dt = datetime.now(timezone.utc) + timedelta(seconds=self.ttl_seconds)
        expires_iso = expires_dt.isoformat()
        with self._lock:
            if len(self._tokens) > 200:
                self._prune_expired_locked(now_mono)
            self._tokens[token] = {
                "username": username,
                "expires_mono": expires_mono,
                "expires_at": expires_iso,
            }
        return {
            "token": token,
            "expires_in_seconds": int(round(self.ttl_seconds)),
            "expires_at": expires_iso,
        }

    def issue(self, username: str) -> str:
        return self.issue_with_meta(username)["token"]

    def resolve(self, token: str) -> Optional[Dict[str, str]]:
        now_mono = time.monotonic()
        with self._lock:
            meta = self._tokens.get(token)
            if not meta:
                return None
            if now_mono >= meta["expires_mono"]:
                self._tokens.pop(token, None)
                return None
            username = meta["username"]
        return get_user(username)

    def revoke(self, token: str) -> None:
        with self._lock:
            self._tokens.pop(token, None)


class LoginRateLimiter:
    """
    Ogranicznik nieudanych prób logowania per adres IP (domyślnie maks. 5 prób).
    Po przekroczeniu limitu blokuje kolejne próby na `lockout_seconds`.
    """

    def __init__(
        self,
        max_attempts: int = DEFAULT_LOGIN_MAX_ATTEMPTS,
        lockout_seconds: float = DEFAULT_LOGIN_LOCKOUT_SECONDS,
        window_seconds: float = DEFAULT_LOGIN_WINDOW_SECONDS,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.lockout_seconds = float(lockout_seconds) if lockout_seconds and lockout_seconds > 0 else float(DEFAULT_LOGIN_LOCKOUT_SECONDS)
        self.window_seconds = float(window_seconds) if window_seconds and window_seconds > 0 else float(DEFAULT_LOGIN_WINDOW_SECONDS)
        self._lock = threading.RLock()
        self._failures: Dict[str, List[float]] = {}
        self._locked_until: Dict[str, float] = {}

    def is_blocked(self, key: str) -> Tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            until = self._locked_until.get(key)
            if until is not None:
                if now < until:
                    return True, max(1, int(math.ceil(until - now)))
                self._locked_until.pop(key, None)
        return False, 0

    def record_failure(self, key: str) -> Tuple[bool, int, int]:
        """
        Rejestruje nieudaną próbę logowania.
        Zwraca krotkę: (czy_zablokowano, retry_after_s, pozostałe_próby).
        """
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            attempts = [ts for ts in self._failures.get(key, []) if ts >= cutoff]
            attempts.append(now)
            if len(attempts) >= self.max_attempts:
                self._failures.pop(key, None)
                self._locked_until[key] = now + self.lockout_seconds
                return True, max(1, int(math.ceil(self.lockout_seconds))), 0
            self._failures[key] = attempts
            return False, 0, self.max_attempts - len(attempts)

    def record_success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)


def get_client_ip() -> str:
    return (request.remote_addr or "unknown").strip() or "unknown"


def authenticate_request(
    token_store: TokenStore,
    rate_limiter: Optional[LoginRateLimiter] = None,
) -> Optional[Dict[str, str]]:
    """
    Próbuje uwierzytelnić bieżące żądanie HTTP w kolejności:
    1. Nagłówek Authorization: Bearer <token> (z weryfikacją TTL)
    2. Nagłówek Authorization: Basic <base64(user:pass)> (z limitem 5 błędnych prób)
    3. Sesja Flask (cookie po zalogowaniu przez formularz WWW, z weryfikacją TTL)
    """
    g.auth_rate_limited = 0

    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        return token_store.resolve(token)

    if auth_header.startswith("Basic "):
        client_ip = get_client_ip()
        if rate_limiter is not None:
            blocked, retry_after = rate_limiter.is_blocked(client_ip)
            if blocked:
                g.auth_rate_limited = retry_after
                return None
        try:
            decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
            username, _, password = decoded.partition(":")
            user = verify_credentials(username, password)
        except Exception:
            user = None

        if user:
            if rate_limiter is not None:
                rate_limiter.record_success(client_ip)
            return user

        if rate_limiter is not None:
            now_locked, retry_after, _ = rate_limiter.record_failure(client_ip)
            if now_locked:
                g.auth_rate_limited = retry_after
        return None

    username = session.get("username")
    if username:
        expires_at = session.get("expires_at")
        if expires_at is not None:
            try:
                if time.time() >= float(expires_at):
                    session.pop("username", None)
                    session.pop("expires_at", None)
                    return None
            except (TypeError, ValueError):
                session.pop("username", None)
                session.pop("expires_at", None)
                return None
        return get_user(username)

    return None


def api_login_required(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Dekorator wymagający zalogowania dla endpointów API (zwraca 401 lub 429 JSON)."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        retry_after = getattr(g, "auth_rate_limited", 0)
        if retry_after:
            resp = jsonify(
                {
                    "error": f"Zbyt wiele nieudanych prób logowania. Spróbuj ponownie za {retry_after} s.",
                    "retry_after_seconds": retry_after,
                }
            )
            resp.status_code = 429
            resp.headers["Retry-After"] = str(retry_after)
            return resp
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
