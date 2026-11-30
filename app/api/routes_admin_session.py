from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Request, Response
from pydantic import Field, StrictStr

from app.api.admin_session import (
    SESSION_COOKIE,
    SESSION_TTL_SECONDS,
    check_origin,
    enforce_csrf,
    make_session,
    read_session,
)
from app.api.deps import client_ip, get_ctx
from app.api.schemas import Strict
from app.errors import NotConfigured, Unauthorized
from app.security import constant_time_equals

router = APIRouter(prefix="/api/v1/admin/session", tags=["admin-session"])


class LoginIn(Strict):
    token: StrictStr = Field(min_length=1, max_length=256)


def _secure(request: Request) -> bool:
    return get_ctx(request).settings.is_prod or request.url.scheme == "https"


def _iso(exp: int) -> str:
    return datetime.fromtimestamp(exp, tz=timezone.utc).isoformat()


@router.post("")
async def login(request: Request, response: Response, body: LoginIn):
    ctx = get_ctx(request)
    check_origin(request)
    expected = ctx.settings.admin_api_token.get_secret_value()
    if not expected:
        raise NotConfigured("Dashboard admin belum dikonfigurasi (ADMIN_API_TOKEN kosong)", code="admin_not_configured")
    super_token = ctx.settings.superadmin_api_token.get_secret_value()
    role = "super" if super_token and constant_time_equals(body.token, super_token) else "admin"
    if role == "admin" and not constant_time_equals(body.token, expected):
        await ctx.auth_fail_limiter.acheck(f"login:{client_ip(request)}")
        raise Unauthorized("Token admin salah")
    cookie, payload = make_session(ctx.settings, role=role)
    response.set_cookie(
        SESSION_COOKIE, cookie, max_age=SESSION_TTL_SECONDS, httponly=True, secure=_secure(request),
        samesite="strict", path="/api/v1/admin",
    )
    return {"data": {"authenticated": True, "csrf": payload["csrf"], "expires_at": _iso(payload["exp"]), "role": role}}


@router.get("")
async def status(request: Request):
    session = read_session(get_ctx(request).settings, request.cookies.get(SESSION_COOKIE))
    if session is None:
        return {"data": {"authenticated": False}}
    return {"data": {"authenticated": True, "csrf": session["csrf"], "expires_at": _iso(session["exp"]), "role": session["role"]}}


@router.delete("")
async def logout(request: Request, response: Response):
    session = read_session(get_ctx(request).settings, request.cookies.get(SESSION_COOKIE))
    if session is not None:
        enforce_csrf(request, session)
    response.delete_cookie(SESSION_COOKIE, path="/api/v1/admin", httponly=True, samesite="strict", secure=_secure(request))
    return {"data": {"authenticated": False}}
