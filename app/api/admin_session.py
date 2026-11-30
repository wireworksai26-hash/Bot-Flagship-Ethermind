from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import urlsplit

from fastapi import Request

from app.config import Settings
from app.errors import Forbidden
from app.security import constant_time_equals

SESSION_COOKIE = "eth_admin"
SESSION_TTL_SECONDS = 8 * 3600
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _key(settings: Settings) -> bytes | None:
    token = settings.admin_api_token.get_secret_value()
    if not token:
        return None
    # Kunci turunan: mengganti ADMIN_API_TOKEN otomatis mencabut semua sesi.
    return hmac.new(b"ethermind-admin-session-v1", token.encode(), hashlib.sha256).digest()


def make_session(settings: Settings, *, now: float | None = None, ttl: int = SESSION_TTL_SECONDS, role: str = "admin") -> tuple[str, dict]:
    key = _key(settings)
    if key is None:
        raise RuntimeError("ADMIN_API_TOKEN belum dikonfigurasi")
    now = time.time() if now is None else now
    payload = {"exp": int(now) + ttl, "csrf": secrets.token_urlsafe(24), "sid": secrets.token_urlsafe(8), "role": role}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(key, body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}", payload


def read_session(settings: Settings, cookie: str | None, *, now: float | None = None) -> dict | None:
    key = _key(settings)
    if key is None or not cookie or cookie.count(".") != 1 or len(cookie) > 600:
        return None
    body, sig = cookie.split(".")
    expected = _b64(hmac.new(key, body.encode(), hashlib.sha256).digest())
    if not constant_time_equals(expected, sig):
        return None
    try:
        payload = json.loads(_unb64(body))
        exp, csrf = int(payload["exp"]), str(payload["csrf"])
    except (ValueError, KeyError, TypeError):
        return None
    if exp <= (time.time() if now is None else now):
        return None
    return {"exp": exp, "csrf": csrf, "sid": str(payload.get("sid", "")), "role": "super" if payload.get("role") == "super" else "admin"}


def check_origin(request: Request) -> None:
    """Tolak permintaan lintas-origin: host pada header Origin harus sama dengan host yang dituju."""
    origin = request.headers.get("origin")
    if not origin:
        return
    if origin == "null" or urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower():
        raise Forbidden("Origin tidak diizinkan", code="bad_origin")


def enforce_csrf(request: Request, session: dict) -> None:
    check_origin(request)
    header = request.headers.get("x-csrf-token", "")
    if not header or not constant_time_equals(header, session["csrf"]):
        raise Forbidden("Token CSRF tidak valid", code="csrf")
