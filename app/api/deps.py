from __future__ import annotations

from fastapi import Request

from app.api.admin_session import SAFE_METHODS, SESSION_COOKIE, enforce_csrf, read_session
from app.context import AppContext
from app.errors import AppError, Forbidden, NotFoundError, Unauthorized
from app.models import User
from app.security import check_bearer, verify_init_data
from app.services.users import upsert_user


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def require_admin(request: Request) -> None:
    """Bearer token (skrip/CLI) atau sesi cookie dashboard. Sesi cookie wajib CSRF untuk metode yang mengubah data."""
    ctx = get_ctx(request)
    if check_bearer(request.headers.get("authorization"), ctx.settings.admin_api_token.get_secret_value()):
        return
    session = read_session(ctx.settings, request.cookies.get(SESSION_COOKIE))
    if session is not None:
        if request.method not in SAFE_METHODS:
            enforce_csrf(request, session)
        request.state.admin_session = session
        return
    await ctx.auth_fail_limiter.acheck(f"admin:{client_ip(request)}")
    raise Unauthorized("Token admin tidak valid")


async def require_super(request: Request) -> None:
    """Hanya superadmin (developer): bearer SUPERADMIN_API_TOKEN atau sesi dasbor ber-role super."""
    ctx = get_ctx(request)
    token = ctx.settings.superadmin_api_token.get_secret_value()
    if token and check_bearer(request.headers.get("authorization"), token):
        return
    session = read_session(ctx.settings, request.cookies.get(SESSION_COOKIE))
    if session is not None and session["role"] == "super" and token:
        if request.method not in SAFE_METHODS:
            enforce_csrf(request, session)
        return
    if session is not None:
        raise Forbidden("Hanya superadmin yang boleh mengakses ini")
    await ctx.auth_fail_limiter.acheck(f"super:{client_ip(request)}")
    raise Unauthorized("Token superadmin tidak valid")


def require_feature(name: str):
    async def dep(request: Request) -> None:
        if not getattr(get_ctx(request).features, name):
            raise NotFoundError("Fitur tidak aktif")

    return dep


async def miniapp_identity(request: Request):
    """Validasi initData dan batasi laju. Mengembalikan WebAppUser."""
    ctx = get_ctx(request)
    header = request.headers.get("authorization", "")
    scheme, _, init_data = header.partition(" ")
    if scheme.lower() != "tma" or not init_data:
        await ctx.auth_fail_limiter.acheck(f"tma:{client_ip(request)}")
        raise Unauthorized("Header Authorization harus 'tma <initData>'")
    try:
        identity = verify_init_data(
            init_data, ctx.settings.bot_token.get_secret_value(), max_age=ctx.settings.initdata_max_age_seconds
        )
    except AppError:
        await ctx.auth_fail_limiter.acheck(f"tma:{client_ip(request)}")
        raise
    await ctx.limiter.acheck(f"tg:{identity.tg_id}")
    return identity


async def load_user(ctx: AppContext, session, identity) -> User:
    user = await upsert_user(session, identity.tg_id, identity.username, identity.first_name)
    if user.is_banned:
        raise Forbidden("Akun Anda diblokir")
    return user
