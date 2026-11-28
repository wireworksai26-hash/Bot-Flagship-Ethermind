from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from collections import deque
from dataclasses import dataclass
from urllib.parse import parse_qsl

from app.errors import BadSignature, RateLimited, Unauthorized

MAX_INITDATA_BYTES = 4096
log = logging.getLogger("security")


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def check_bearer(header_value: str | None, expected: str) -> bool:
    if not expected or not header_value:
        return False
    scheme, _, token = header_value.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return False
    return constant_time_equals(token.strip(), expected)


def sign_payload(secret: str, timestamp: int, body: bytes) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def verify_signed_payload(
    secret: str, timestamp_header: str | None, signature_header: str | None, body: bytes, *, tolerance: int, now: float | None = None
) -> None:
    if not secret:
        raise BadSignature("Rahasia webhook belum dikonfigurasi")
    if not timestamp_header or not signature_header:
        raise BadSignature("Header tanda tangan tidak lengkap")
    try:
        ts = int(timestamp_header)
    except ValueError:
        raise BadSignature("Timestamp tidak valid") from None
    current = time.time() if now is None else now
    if abs(current - ts) > tolerance:
        raise BadSignature("Timestamp di luar batas toleransi")
    expected = sign_payload(secret, ts, body)
    if not constant_time_equals(expected, signature_header.strip().lower()):
        raise BadSignature()


@dataclass(frozen=True)
class WebAppUser:
    tg_id: int
    first_name: str | None
    username: str | None
    language_code: str | None


def verify_init_data(init_data: str, bot_token: str, *, max_age: int, now: float | None = None) -> WebAppUser:
    """Validasi Telegram WebApp initData sesuai dokumentasi resmi (HMAC-SHA256)."""
    if not bot_token:
        raise Unauthorized("Bot belum dikonfigurasi")
    if not init_data or len(init_data.encode("utf-8")) > MAX_INITDATA_BYTES:
        raise Unauthorized("initData tidak valid")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise Unauthorized("initData tidak valid") from None
    data = dict(pairs)
    if len(data) != len(pairs):
        raise Unauthorized("initData tidak valid")
    received_hash = data.pop("hash", None)
    if not received_hash:
        raise Unauthorized("initData tidak valid")
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()

    def _digest(fields: dict[str, str]) -> str:
        check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        return hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()

    # Dokumentasi Telegram: metode HMAC memakai semua field kecuali hash (termasuk signature bila ada).
    # Varian tanpa signature tetap diterima; keduanya butuh rahasia bot sehingga tidak bisa dipalsukan.
    candidates = [_digest(data)]
    if "signature" in data:
        candidates.append(_digest({k: v for k, v in data.items() if k != "signature"}))
    if not any(constant_time_equals(c, received_hash.lower()) for c in candidates):
        raise Unauthorized("initData tidak valid")
    try:
        auth_date = int(data.get("auth_date", ""))
    except ValueError:
        raise Unauthorized("initData tidak valid") from None
    current = time.time() if now is None else now
    if auth_date > current + 60:
        raise Unauthorized("initData tidak valid")
    if current - auth_date > max_age:
        raise Unauthorized("Sesi mini app kedaluwarsa, buka ulang dari bot")
    try:
        user = json.loads(data.get("user", ""))
        tg_id = int(user["id"])
    except (ValueError, KeyError, TypeError):
        raise Unauthorized("initData tidak valid") from None
    if tg_id <= 0 or user.get("is_bot"):
        raise Unauthorized("initData tidak valid")
    return WebAppUser(
        tg_id=tg_id,
        first_name=user.get("first_name"),
        username=user.get("username"),
        language_code=user.get("language_code"),
    )


def build_init_data(
    user: dict, bot_token: str, *, auth_date: int | None = None, extra: dict[str, str] | None = None
) -> str:
    """Hanya untuk tes dan demo: buat initData yang valid (field tambahan ikut dalam HMAC)."""
    from urllib.parse import urlencode

    fields = {"auth_date": str(auth_date if auth_date is not None else int(time.time())), "user": json.dumps(user, separators=(",", ":"))}
    fields.update(extra or {})
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class RateLimiter:
    """Jendela geser per kunci, memori terbatas."""

    def __init__(self, limit: int, window_seconds: float = 60.0, max_keys: int = 50_000):
        self.limit = limit
        self.window = window_seconds
        self.max_keys = max_keys
        self._hits: dict[str, deque[float]] = {}

    def check(self, key: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if len(self._hits) > self.max_keys:
            self._evict(now)
        q = self._hits.setdefault(key, deque())
        cutoff = now - self.window
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= self.limit:
            raise RateLimited(details={"retry_after": max(1, int(self.window - (now - q[0])))})
        q.append(now)

    async def acheck(self, key: str) -> None:
        self.check(key)

    def _evict(self, now: float) -> None:
        cutoff = now - self.window
        for k in [k for k, q in self._hits.items() if not q or q[-1] <= cutoff]:
            del self._hits[k]
        if len(self._hits) > self.max_keys:
            self._hits.clear()


class RedisRateLimiter:
    """Pembatas laju jendela tetap yang dibagi antar-instance lewat Redis.

    Jika Redis tidak dapat dihubungi, jatuh ke pembatas lokal per proses (fail-open terkontrol) dan mencatat peringatan.
    """

    def __init__(self, redis, limit: int, window_seconds: int = 60, prefix: str = "rl:"):
        self.redis = redis
        self.limit = limit
        self.window = int(window_seconds)
        self.prefix = prefix
        self._fallback = RateLimiter(limit, window_seconds)

    async def acheck(self, key: str) -> None:
        name = f"{self.prefix}{key}"
        try:
            count = await self.redis.incr(name)
            if count == 1:
                await self.redis.expire(name, self.window)
            ttl = await self.redis.ttl(name)
            if ttl == -1:
                await self.redis.expire(name, self.window)
                ttl = self.window
        except Exception as exc:  # semua kegagalan Redis diperlakukan sama; CancelledError bukan Exception
            log.warning("Redis rate limiter tidak tersedia, memakai pembatas lokal: %s", type(exc).__name__)
            self._fallback.limit = self.limit
            self._fallback.check(key)
            return
        if count > self.limit:
            raise RateLimited(details={"retry_after": max(1, int(ttl) if ttl and ttl > 0 else self.window)})
