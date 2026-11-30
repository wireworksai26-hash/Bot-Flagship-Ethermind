from __future__ import annotations

from sqlalchemy import select

from app.context import AppContext
from app.clock import utcnow
from app.errors import ConflictError, InvalidTransition, PaymentError
from app.models import ChargeRecord, Delivery, Order, Payment
from app.services import orders as osvc
from app.services.delivery import deliver_order
from app.services.packages import auto_send_for_order
from app.services.payments import Outcome, approve_review, confirm_payment, mark_refunded
from app.services.audit import audit
from app.states import DeliveryStatus, OrderStatus, PaymentStatus, ensure_transition


async def approve_and_deliver(ctx: AppContext, public_id: str, actor: str = "admin") -> Order:
    async with ctx.db.begin() as s:
        order = await approve_review(s, public_id, actor)
        oid = order.id
    await deliver_order(ctx.db, ctx.notifier, ctx.settings, oid)
    await auto_send_for_order(ctx, public_id)
    async with ctx.db.session() as s:
        return await osvc.get_order(s, public_id)


async def refund_order(ctx: AppContext, public_id: str, *, manual_done: bool = False, actor: str = "admin") -> Order:
    async with ctx.db.session() as s:
        order = await osvc.get_order(s, public_id)
        payment = await s.scalar(
            select(Payment)
            .where(
                Payment.order_id == order.id,
                Payment.status.in_([PaymentStatus.CONFIRMED, PaymentStatus.MISMATCH, PaymentStatus.LATE]),
            )
            .order_by(Payment.id.desc())
        )
        tg_id = order.user.tg_id
        status = order.status
    ensure_transition(status, OrderStatus.REFUNDED)
    if payment is None:
        raise PaymentError("Tidak ada pembayaran yang dapat direfund")
    if not manual_done:
        provider = ctx.providers.get(payment.provider)
        if provider is None:
            raise ConflictError("Provider tidak aktif. Refund manual lalu ulangi dengan manual_done", code="manual_refund")
        try:
            await provider.refund(payment, tg_id=tg_id)
        except PaymentError as exc:
            if exc.code in ("manual_refund", "refund_unavailable"):
                raise ConflictError(
                    "Lakukan refund manual di dashboard gateway, lalu ulangi dengan manual_done=true",
                    code="manual_refund",
                ) from exc
            raise
    async with ctx.db.begin() as s:
        refunded = await mark_refunded(s, public_id, actor)
        buyer_tg = refunded.user.tg_id
    try:
        await ctx.notifier.send_message(
            buyer_tg, f"Pesanan {public_id} telah dikembalikan dananya (refund). Jika belum masuk, hubungi admin dengan kode pesanan."
        )
    except Exception:
        pass
    return refunded


async def fulfill_order(ctx: AppContext, public_id: str, actor: str = "admin") -> Order:
    async with ctx.db.begin() as s:
        order = await osvc.get_order(s, public_id, lock=True)
        if order.status != OrderStatus.PAID:
            raise InvalidTransition("Hanya pesanan paid yang bisa ditandai selesai")
        delivery = await s.scalar(select(Delivery).where(Delivery.order_id == order.id))
        if delivery is None or delivery.status != DeliveryStatus.SENT:
            raise ConflictError("Pengiriman belum terkirim ke pembeli", code="delivery_not_sent")
        order.status = ensure_transition(order.status, OrderStatus.FULFILLED)
        order.fulfilled_at = utcnow()
        await audit(s, actor, "order.fulfill", "order", order.public_id)
        return order


async def mark_paid_manual(ctx: AppContext, public_id: str, actor: str = "admin") -> Order:
    """Admin memastikan uang sudah masuk (QRIS statis tanpa gateway), lalu pesanan diproses seperti pembayaran biasa."""
    if "qris_static" not in ctx.providers:
        raise PaymentError("Konfirmasi manual hanya untuk provider qris_static", code="not_enabled")
    async with ctx.db.begin() as s:
        order = await osvc.get_order(s, public_id)
        if order.status != "pending":
            raise InvalidTransition(f"Pesanan berstatus {order.status}, hanya pesanan pending yang bisa ditandai lunas")
        charge = await s.scalar(select(ChargeRecord).where(ChargeRecord.order_id == order.id))
        if charge is None or charge.provider != "qris_static":
            raise PaymentError("Pesanan ini tidak dibayar lewat qris_static", code="wrong_provider")
        res = await confirm_payment(
            s, provider="qris_static", event_id=f"manual-{order.public_id}", order_public_id=order.public_id,
            amount=order.total, currency=order.currency, raw={"confirmed_by": actor},
        )
        await audit(s, actor, "payment.manual_confirmed", "order", order.public_id)
        oid, deliver = order.id, res.deliver
    if deliver:
        await deliver_order(ctx.db, ctx.notifier, ctx.settings, oid)
        await auto_send_for_order(ctx, public_id)
    async with ctx.db.session() as s:
        return await osvc.get_order(s, public_id)
