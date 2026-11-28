from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

from app.api.deps import client_ip, get_ctx
from app.errors import AppError, BadSignature, NotFoundError, ValidationFailed
from app.models import ProcessedUpdate
from app.security import constant_time_equals
from app.services.payment_flow import process_webhook_event

log = logging.getLogger("webhooks")
router = APIRouter(tags=["webhooks"])


async def read_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise ValidationFailed("Body terlalu besar")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise ValidationFailed("Body terlalu besar")
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/webhooks/payments/{provider_name}")
async def payment_webhook(provider_name: str, request: Request):
    ctx = get_ctx(request)
    provider = ctx.providers.get(provider_name)
    if provider is None or not provider.supports_webhook:
        raise NotFoundError("Provider tidak dikenal")
    body = await read_body(request, ctx.settings.max_body_bytes)
    try:
        event = provider.verify_webhook(request.headers, body)
    except BadSignature:
        await ctx.auth_fail_limiter.acheck(f"webhook:{client_ip(request)}")
        log.warning("Webhook %s: tanda tangan ditolak dari %s", provider_name, client_ip(request))
        raise
    result = await process_webhook_event(ctx, event)
    outcome = result.outcome.value if result else f"ignored_{event.status}"
    return {"ok": True, "outcome": outcome}


@router.post("/webhooks/telegram")
async def telegram_webhook(request: Request):
    ctx = get_ctx(request)
    if ctx.bot is None or ctx.dispatcher is None:
        raise NotFoundError("Webhook Telegram tidak aktif")
    secret = ctx.settings.telegram_webhook_secret.get_secret_value()
    header = request.headers.get("x-telegram-bot-api-secret-token", "")
    if not secret or not constant_time_equals(header, secret):
        await ctx.auth_fail_limiter.acheck(f"tgwebhook:{client_ip(request)}")
        raise BadSignature("Secret webhook tidak valid")
    body = await read_body(request, ctx.settings.max_body_bytes)
    from aiogram.types import Update

    try:
        update = Update.model_validate_json(body)
    except Exception:
        raise ValidationFailed("Update tidak valid") from None
    try:
        async with ctx.db.begin() as s:
            async with s.begin_nested():
                s.add(ProcessedUpdate(update_id=update.update_id))
                await s.flush()
    except IntegrityError:
        return {"ok": True, "duplicate": True}
    try:
        await ctx.dispatcher.feed_update(ctx.bot, update)
    except Exception:
        async with ctx.db.begin() as s:
            await s.execute(delete(ProcessedUpdate).where(ProcessedUpdate.update_id == update.update_id))
        log.exception("feed_update gagal update_id=%s", update.update_id)
        raise AppError("Gagal memproses update")
    return {"ok": True}
