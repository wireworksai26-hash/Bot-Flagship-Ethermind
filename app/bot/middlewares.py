from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, Update

from app.context import AppContext
from app.errors import AppError, RateLimited
from app.security import WebAppUser
from app.services.users import upsert_user

log = logging.getLogger("bot.mw")

GENERIC = "Terjadi kesalahan di sistem kami. Coba lagi sebentar lagi."


async def _tell(update: Update, text: str, *, alert: bool = False) -> None:
    try:
        if update.callback_query is not None:
            await update.callback_query.answer(text[:190], show_alert=alert)
        elif update.message is not None:
            await update.message.answer(text)
        elif update.pre_checkout_query is not None:
            await update.pre_checkout_query.answer(ok=False, error_message=text[:190])
    except Exception:
        log.debug("Gagal mengirim pesan error ke pengguna", exc_info=True)


class ErrorMiddleware(BaseMiddleware):
    """Satu tempat untuk mengubah error menjadi pesan ramah; error tak terduga dicatat lengkap."""

    async def __call__(self, handler: Callable[[Update, dict], Awaitable[Any]], event: Update, data: dict[str, Any]):
        try:
            return await handler(event, data)
        except AppError as exc:
            if exc.status >= 500:
                log.error("AppError %s", exc.code, exc_info=exc)
            await _tell(event, exc.message, alert=True)
        except Exception:
            log.exception("Kesalahan tak terduga update_id=%s", event.update_id)
            await _tell(event, GENERIC, alert=True)


class ContextMiddleware(BaseMiddleware):
    def __init__(self, ctx: AppContext):
        self.ctx = ctx

    async def __call__(self, handler: Callable[[Update, dict], Awaitable[Any]], event: Update, data: dict[str, Any]):
        user = data.get("event_from_user")
        if user is None or user.is_bot:
            return await handler(event, data)
        try:
            await self.ctx.limiter.acheck(f"tg:{user.id}")
        except RateLimited:
            await _tell(event, "Pelan-pelan ya, terlalu banyak permintaan. Coba lagi sebentar.")
            return None
        async with self.ctx.db.begin() as s:
            db_user = await upsert_user(s, user.id, user.username, user.first_name)
            banned = db_user.is_banned
        if banned:
            await _tell(event, "Akun Anda tidak dapat menggunakan layanan ini.", alert=True)
            return None
        data["identity"] = WebAppUser(
            tg_id=user.id, first_name=user.first_name, username=user.username, language_code=user.language_code
        )
        data["ctx"] = self.ctx
        return await handler(event, data)


__all__ = ["ErrorMiddleware", "ContextMiddleware", "Message", "CallbackQuery"]
