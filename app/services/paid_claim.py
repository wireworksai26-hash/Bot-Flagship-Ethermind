"""Pembeli QRIS statis menekan "Saya sudah bayar": beri tahu admin agar mengecek mutasi. Tidak mengubah status pesanan."""
from __future__ import annotations

import logging
import time
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.context import AppContext
from sqlalchemy import select

from app.models import AuditLog, Order
from app.services.audit import audit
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
        f"🙋 Pembeli {who} ({tg_id}) mengaku sudah bayar.\n"
        f"🧾 Pesanan {order.public_id}: {format_money(order.total, order.currency)}\n"
        "Cek mutasi merchant, lalu konfirmasi bila uang sudah masuk."
    )
    bot = bot or ctx.bot
    sent = 0
    if bot is not None:
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="✅ Konfirmasi lunas", callback_data=f"apay:{order.public_id}")]]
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
    try:
        async with ctx.db.begin() as s:
            await audit(s, f"buyer:{tg_id}", "payment.claimed", "order", order.public_id)
    except Exception:
        log.warning("Gagal mencatat klaim bayar untuk %s", order.public_id, exc_info=True)
    return "sent"


async def claimed_ids(s, public_ids: list[str]) -> set[str]:
    """Kode pesanan (dari daftar yang diberikan) yang pembelinya pernah menekan 'Saya sudah bayar'."""
    if not public_ids:
        return set()
    rows = await s.scalars(
        select(AuditLog.entity_id).where(
            AuditLog.action == "payment.claimed", AuditLog.entity == "order", AuditLog.entity_id.in_(public_ids)
        )
    )
    return set(rows.all())
