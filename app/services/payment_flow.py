from __future__ import annotations

import logging

from app.context import AppContext
from app.payments.base import WebhookEvent
from app.services.delivery import deliver_order
from app.services.packages import auto_send_for_order
from app.services.payments import Outcome, PaymentResult, confirm_payment

log = logging.getLogger("payment_flow")

ALERT_OUTCOMES = {Outcome.NEEDS_REVIEW, Outcome.DUPLICATE_CHARGE, Outcome.ORPHAN}


BUYER_MESSAGES = {
    Outcome.NEEDS_REVIEW: (
        "⏳ Pembayaran untuk pesanan {pid} sudah kami terima, tetapi perlu ditinjau admin terlebih dahulu. "
        "Kami akan menghubungi Anda. Jika ada kesalahan jumlah atau pesanan tidak bisa diproses, dana dikembalikan."
    ),
    Outcome.DUPLICATE_CHARGE: (
        "⚠️ Kami mendeteksi pembayaran ganda untuk pesanan {pid}. Pembayaran kedua akan dikembalikan oleh admin."
    ),
}


async def _tell_buyer(ctx: AppContext, result: PaymentResult) -> None:
    template = BUYER_MESSAGES.get(result.outcome)
    if template is None or result.order is None:
        return
    try:
        await ctx.notifier.send_message(result.order.user.tg_id, template.format(pid=result.order.public_id))
    except Exception:
        log.warning("Gagal memberi tahu pembeli untuk %s", result.order.public_id, exc_info=True)


async def process_confirmed_payment(
    ctx: AppContext, *, provider: str, event_id: str, order_public_id: str, amount: int, currency: str, raw: dict | None = None
) -> PaymentResult:
    """Satu jalur untuk semua sumber pembayaran: konfirmasi, kirim produk, beri tahu admin bila perlu."""
    async with ctx.db.begin() as s:
        result = await confirm_payment(
            s,
            provider=provider,
            event_id=event_id,
            order_public_id=order_public_id,
            amount=amount,
            currency=currency,
            raw=raw,
        )
    if result.outcome in ALERT_OUTCOMES:
        reason = result.order.review_reason if result.order else "pesanan tidak dikenal"
        try:
            await ctx.notifier.alert_admins(
                f"⚠️ Pembayaran perlu perhatian: {result.outcome.value} | pesanan {order_public_id} | "
                f"{amount} {currency} via {provider} | {reason or ''}"
            )
        except Exception:
            log.exception("Gagal mengirim alert admin")
    await _tell_buyer(ctx, result)
    if result.deliver and result.order is not None:
        try:
            await deliver_order(ctx.db, ctx.notifier, ctx.settings, result.order.id)
        except Exception:
            log.exception("Pengiriman inline gagal; worker akan mencoba lagi")
        await auto_send_for_order(ctx, result.order.public_id)
    return result


async def process_webhook_event(ctx: AppContext, event: WebhookEvent) -> PaymentResult | None:
    if event.status != "paid":
        return None
    return await process_confirmed_payment(
        ctx,
        provider=event.provider,
        event_id=event.event_id,
        order_public_id=event.order_public_id,
        amount=event.amount,
        currency=event.currency,
        raw=event.raw,
    )
