from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)

from app.errors import DeliveryBlocked, DeliveryTransient
from app.util import redact

log = logging.getLogger("notifier")

_BLOCKED_HINTS = ("chat not found", "user is deactivated", "bot was blocked", "peer_id_invalid")


class TelegramNotifier:
    def __init__(self, bot: Bot, admin_ids: frozenset[int]):
        self.bot = bot
        self.admin_ids = admin_ids

    async def _call(self, coro_factory):
        try:
            return await coro_factory()
        except TelegramForbiddenError as exc:
            raise DeliveryBlocked(str(exc)) from exc
        except TelegramRetryAfter as exc:
            raise DeliveryTransient(f"retry_after={exc.retry_after}") from exc
        except (TelegramNetworkError, TelegramServerError, asyncio.TimeoutError) as exc:
            raise DeliveryTransient(type(exc).__name__) from exc
        except TelegramBadRequest as exc:
            if any(h in str(exc).lower() for h in _BLOCKED_HINTS):
                raise DeliveryBlocked(str(exc)) from exc
            raise DeliveryTransient(f"bad_request: {exc}"[:200]) from exc
        except TelegramAPIError as exc:
            raise DeliveryTransient(type(exc).__name__) from exc

    async def send_message(self, tg_id: int, text: str) -> None:
        for part in _split(text):
            await self._call(lambda p=part: self.bot.send_message(tg_id, p, disable_web_page_preview=True))

    async def send_document(self, tg_id: int, file_id: str, caption: str) -> None:
        await self._call(lambda: self.bot.send_document(tg_id, file_id, caption=caption[:1000]))

    async def alert_admins(self, text: str) -> None:
        for admin in self.admin_ids:
            try:
                await self.bot.send_message(admin, text[:3900])
            except Exception as exc:
                log.warning("Alert ke admin %s gagal: %s", admin, type(exc).__name__)


class LogNotifier:
    """Dipakai saat bot tidak aktif (mode API saja, demo, atau tes)."""

    def __init__(self):
        self.messages: list[tuple[int, str]] = []
        self.alerts: list[str] = []

    async def send_message(self, tg_id: int, text: str) -> None:
        self.messages.append((tg_id, text))
        log.info("send_message tg_id=%s len=%s", tg_id, len(text))

    async def send_document(self, tg_id: int, file_id: str, caption: str) -> None:
        self.messages.append((tg_id, f"[dokumen {file_id}] {caption}"))

    async def alert_admins(self, text: str) -> None:
        self.alerts.append(text)
        log.warning("ALERT: %s", redact(text))


def _split(text: str, limit: int = 3900) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts, buf = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if buf:
                parts.append(buf)
                buf = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(buf) + len(line) + 1 > limit:
            parts.append(buf)
            buf = line
        else:
            buf = f"{buf}\n{line}" if buf else line
    if buf:
        parts.append(buf)
    return parts
