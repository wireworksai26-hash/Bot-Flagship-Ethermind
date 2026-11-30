"""Pembeli QRIS statis menekan "Saya sudah bayar": beri tahu admin agar mengecek mutasi. Tidak mengubah status pesanan."""
from __future__ import annotations

import logging
import time
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.context import AppContext
from app.models import Order
from app.util import format_money

log = logging.getLogger("paid_claim")

COOLDOWN_SECONDS = 180.0
_notified: dict[str, float] = {}


def reset_cooldowns() -> None:
    _notified.clear()


async def claim_paid(
    ctx: AppContext, order: Order, *, tg_id: int, username: str | None, first_name: str | None, bot: Any = None
) -> str:
    """Mengembalikan "sent", "cooldown", atau "failed"."""
    now = time.monotonic()
    if len(_notified) > 1000:
        for k in [k for k, t in _notified.items() if now - t > COOLDOWN_SECONDS]:
            del _notified[k]
    last = _notified.get(order.public_id)
    if last is not None and now - last < COOLDOWN_SECONDS:
        return "cooldown"
    _notified[order.public_id] = now

    who = f"@{username}" if username else (first_name or str(tg_id))
    text = (
        f"Pembeli {who} ({tg_id}) mengaku sudah bayar.\n"
        f"Pesanan {order.public_id}: {format_money(order.total, order.currency)}\n"
        "Cek mutasi merchant, lalu konfirmasi bila uang sudah masuk."
    )
    bot = bot or ctx.bot
    sent = 0
    if bot is not None:
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Konfirmasi lunas", callback_data=f"apay:{order.public_id}")]]
        )
        for admin_id in sorted(ctx.settings.admin_id_set):
            try:
                await bot.send_message(admin_id, text, reply_markup=markup)
                sent += 1
            except Exception:
                log.warning("Gagal memberi tahu admin %s soal pesanan %s", admin_id, order.public_id)
    else:
        try:
            await ctx.notifier.alert_admins(f"{text}\n/bayar {order.public_id}")
            sent = 1
        except Exception:
            log.warning("Gagal memberi tahu admin soal pesanan %s", order.public_id)
    if sent == 0:
        _notified.pop(order.public_id, None)
        return "failed"
    return "sent"
