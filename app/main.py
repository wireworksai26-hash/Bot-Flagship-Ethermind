from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from app import __version__
from app.api import routes_admin, routes_admin_dashboard, routes_admin_session, routes_miniapp, routes_superadmin, routes_webhooks
from app.api.errors import install_error_handlers
from app.bot.notifier import LogNotifier
from app.config import Settings, load_settings
from app.covers import render_cover
from app.errors import NotFoundError
from app.models import Product
from app.services.catalog import SKU_RE
from app.context import AppContext
from app.db import Database
from app.payments.registry import build_providers
from app.security import RateLimiter, RedisRateLimiter
from app.services.ai import build_llm
from app.services.delivery import Notifier
from app.workers import worker_loop

log = logging.getLogger("app")
request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")

STATIC_DIR = Path(__file__).parent / "miniapp" / "static"
LANDING_DIR = Path(__file__).parent / "landing" / "static"
ADMIN_STATIC_DIR = Path(__file__).parent / "admin" / "static"
ADMIN_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; "
    "font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'"
)
LANDING_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'none'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
MINIAPP_CSP = (
    "default-src 'self'; script-src 'self' https://telegram.org; style-src 'self'; img-src 'self' data: blob: https://t.me; "
    "connect-src 'self'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors https://web.telegram.org https://webk.telegram.org https://webz.telegram.org"
)


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


def build_context(
    settings: Settings,
    *,
    db: Database | None = None,
    notifier: Notifier | None = None,
    bot=None,
    dispatcher=None,
    llm=None,
    stars_refund=None,
    redis=None,
) -> AppContext:
    if redis is None and settings.redis_url:
        import redis.asyncio as aioredis

        redis = aioredis.from_url(settings.redis_url)
    if redis is not None:
        limiter = RedisRateLimiter(redis, settings.rate_limit_per_minute, 60, prefix="rl:user:")
        auth_limiter = RedisRateLimiter(redis, 10, 60, prefix="rl:auth:")
    else:
        limiter = RateLimiter(settings.rate_limit_per_minute, 60)
        auth_limiter = RateLimiter(10, 60)
    ctx = AppContext(
        settings=settings,
        db=db or Database(settings.database_url),
        providers=build_providers(settings, stars_refund=stars_refund),
        notifier=notifier or LogNotifier(),
        limiter=limiter,
        auth_fail_limiter=auth_limiter,
        llm=llm if llm is not None else build_llm(settings),
        bot=bot,
        dispatcher=dispatcher,
    )
    if redis is not None:
        ctx.extras["redis"] = redis
    return ctx


def create_app(settings: Settings | None = None, *, ctx: AppContext | None = None, run_workers: bool = True) -> FastAPI:
    settings = settings or load_settings()
    ctx = ctx or build_context(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await ctx.db.create_all()
        stop = asyncio.Event()
        task = asyncio.create_task(worker_loop(ctx, stop)) if run_workers else None
        try:
            yield
        finally:
            stop.set()
            if task:
                try:
                    await asyncio.wait_for(task, timeout=10)
                except asyncio.TimeoutError:
                    task.cancel()
            redis = ctx.extras.get("redis")
            if redis is not None:
                await redis.aclose()
            await ctx.db.dispose()

    docs = None if settings.is_prod else "/docs"
    app = FastAPI(title="Ethermind Flagship Bot", version=__version__, lifespan=lifespan, docs_url=docs, redoc_url=None, openapi_url="/openapi.json" if docs else None)
    app.state.ctx = ctx
    install_error_handlers(app)

    if settings.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type"],
            allow_credentials=False,
        )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        rid = request.headers.get("x-request-id", "")[:64] or uuid.uuid4().hex[:12]
        request.state.request_id = rid
        token = request_id_var.set(rid)
        try:
            if request.method in ("POST", "PUT", "PATCH"):
                length = request.headers.get("content-length")
                if length is None and "chunked" in request.headers.get("transfer-encoding", "").lower():
                    return JSONResponse({"error": {"code": "length_required", "message": "Content-Length wajib."}}, status_code=411)
                if length and length.isdigit() and int(length) > settings.max_body_bytes:
                    return JSONResponse({"error": {"code": "payload_too_large", "message": "Body terlalu besar."}}, status_code=413)
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = rid
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith("/miniapp"):
            response.headers["Content-Security-Policy"] = MINIAPP_CSP
        elif request.url.path == "/" or request.url.path.startswith("/site"):
            response.headers["Content-Security-Policy"] = LANDING_CSP
            response.headers["X-Frame-Options"] = "DENY"
            response.headers.setdefault("Cache-Control", "no-cache")
        elif request.url.path.startswith("/admin"):
            response.headers["Content-Security-Policy"] = ADMIN_CSP
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Cache-Control"] = "no-cache"
        else:
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/health", tags=["ops"])
    async def health():
        try:
            async with ctx.db.session() as s:
                await s.execute(select(1))
        except Exception:
            return JSONResponse({"status": "degraded", "db": False}, status_code=503)
        return {"status": "ok", "version": __version__, "build": (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "")[:7] or "lokal", "features": ctx.features.enabled()}

    @app.get("/covers/{sku}.svg", tags=["public"], include_in_schema=False)
    async def cover(sku: str):
        if not SKU_RE.match(sku):
            raise NotFoundError("Produk tidak ditemukan")
        async with ctx.db.session() as s:
            product = await s.scalar(select(Product).where(Product.sku == sku, Product.is_active.is_(True)))
        if product is None:
            raise NotFoundError("Produk tidak ditemukan")
        return Response(render_cover(product.sku, product.kind), media_type="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=3600", "Content-Security-Policy": "default-src 'none'; style-src 'none'"})

    if settings.landing_page and LANDING_DIR.exists():
        landing_html = (LANDING_DIR / "index.html").read_text(encoding="utf-8")
        username = settings.public_bot_username.strip().lstrip("@")
        bot_url = f"https://t.me/{username}" if re.fullmatch(r"[A-Za-z0-9_]{4,32}", username) else "#paket"
        landing_html = landing_html.replace("{{BOT_URL}}", bot_url)

        @app.get("/", include_in_schema=False)
        async def landing():
            return HTMLResponse(landing_html)

        app.mount("/site", StaticFiles(directory=LANDING_DIR), name="site")

    app.include_router(routes_webhooks.router)
    app.include_router(routes_admin_session.router)
    app.include_router(routes_admin.router)
    app.include_router(routes_admin_dashboard.router)
    app.include_router(routes_superadmin.router)
    if settings.admin_dashboard and ADMIN_STATIC_DIR.exists():
        app.mount("/admin", StaticFiles(directory=ADMIN_STATIC_DIR, html=True), name="admin")
    if ctx.features.miniapp:
        app.include_router(routes_miniapp.router)
        if STATIC_DIR.exists():
            app.mount("/miniapp", StaticFiles(directory=STATIC_DIR, html=True), name="miniapp")
    return app
