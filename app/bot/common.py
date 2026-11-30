from __future__ import annotations

import logging
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.models import Order
from app.util import format_money

log = logging.getLogger("bot")

STATUS_LABEL = {
    "pending": "⏳ menunggu pembayaran",
    "paid": "✅ sudah dibayar",
    "fulfilled": "📦 selesai dan terkirim",
    "expired": "⌛ kedaluwarsa",
    "cancelled": "❌ dibatalkan",
    "needs_review": "🔎 sedang ditinjau admin",
    "refunded": "↩️ dikembalikan",
}

KIND_EMOJI = {"key": "🔑", "link": "🔗", "file": "📄", "manual": "🛠️"}


def kind_emoji(kind: str) -> str:
    return KIND_EMOJI.get(kind, "🛍️")

_BUDGET_RE = re.compile(r"^(\d+(?:[.,]\d+)?)\s*(jt|juta|rb|ribu|k)?$", re.IGNORECASE)


def parse_budget(text: str) -> int | None:
    """'1.500.000', '1,5jt', '750rb' -> bilangan bulat Rupiah; None bila tidak valid."""
    t = text.strip().lower().replace("rp", "").replace(" ", "")
    m = _BUDGET_RE.match(t)
    if not m:
        digits = t.replace(".", "").replace(",", "")
        return int(digits) if digits.isdigit() and 0 < len(digits) <= 12 else None
    number, unit = m.group(1), (m.group(2) or "").lower()
    if unit:
        value = float(number.replace(",", "."))
        mult = 1_000_000 if unit in ("jt", "juta") else 1_000
        return int(round(value * mult))
    digits = number.replace(".", "").replace(",", "")
    return int(digits) if digits.isdigit() and len(digits) <= 12 else None


def local_time(order: Order, tz_name: str) -> str:
    return order.expires_at.astimezone(ZoneInfo(tz_name)).strftime("%H:%M")


def order_summary(order: Order) -> str:
    lines = [f"🧾 Pesanan {order.public_id}", f"Status: {STATUS_LABEL.get(order.status, order.status)}"]
    for ln in order.lines:
        lines.append(f"{kind_emoji(ln.kind)} {ln.name} x{ln.qty} = {format_money(ln.line_total, order.currency)}")
    lines.append(f"💰 Total: {format_money(order.total, order.currency)}")
    return "\n".join(lines)


async def reply(event: Message | CallbackQuery, text: str, kb: InlineKeyboardMarkup | None = None, *, edit: bool = False) -> None:
    """Kirim atau edit pesan dengan aman; tidak pernah melempar error karena 'message is not modified'."""
    if isinstance(event, CallbackQuery):
        msg = event.message
        if edit and isinstance(msg, Message):
            try:
                await msg.edit_text(text, reply_markup=kb)
                return
            except TelegramBadRequest as exc:
                if "not modified" in str(exc).lower():
                    return
        if msg is not None:
            await msg.answer(text, reply_markup=kb)
        return
    await event.answer(text, reply_markup=kb)


def ttl_text(minutes: int) -> str:
    return str(timedelta(minutes=minutes))[:-3] if minutes >= 60 else f"{minutes} menit"
