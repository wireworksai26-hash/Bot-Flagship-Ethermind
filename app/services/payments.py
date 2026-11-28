from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.errors import InvalidTransition, NotFoundError, OutOfStock, PaymentError
from app.models import Delivery, Order, Payment, StockItem
from app.services.audit import audit
from app.services.orders import release_stock, reserve_stock
from app.states import (
    CURRENCIES,
    DeliveryStatus,
    OrderStatus,
    PaymentStatus,
    ProductKind,
    StockStatus,
    ensure_transition,
)
from app.util import is_strict_int


class Outcome(StrEnum):
    CONFIRMED = "confirmed"
    LATE_RECOVERED = "late_recovered"
    DUPLICATE_EVENT = "duplicate_event"
    DUPLICATE_CHARGE = "duplicate_charge"
    NEEDS_REVIEW = "needs_review"
    ORPHAN = "orphan"


@dataclass
class PaymentResult:
    outcome: Outcome
    order: Order | None
    payment: Payment | None
    deliver: bool = False


async def _ensure_delivery(s: AsyncSession, order: Order) -> None:
    existing = await s.scalar(select(Delivery).where(Delivery.order_id == order.id))
    if existing is None:
        s.add(Delivery(order_id=order.id, status=DeliveryStatus.PENDING, attempts=0))
        await s.flush()


async def _reserve_for_late_payment(s: AsyncSession, order: Order) -> None:
    for line in order.lines:
        if line.kind != ProductKind.KEY:
            continue
        held = await s.scalars(
            select(StockItem.id).where(
                StockItem.order_id == order.id,
                StockItem.product_id == line.product_id,
                StockItem.status.in_([StockStatus.RESERVED, StockStatus.SOLD]),
            )
        )
        have = len(held.all())
        if have >= line.qty:
            continue
        await reserve_stock(s, line.product_id, line.qty - have, order.id, None)


def _validate_event(provider: str, event_id: str, amount: Any, currency: Any) -> None:
    if not provider or not isinstance(provider, str) or len(provider) > 24:
        raise PaymentError("Provider tidak valid")
    if not event_id or not isinstance(event_id, str) or len(event_id) > 128:
        raise PaymentError("event_id tidak valid")
    if not is_strict_int(amount) or amount <= 0:
        raise PaymentError("Jumlah pembayaran tidak valid")
    if currency not in CURRENCIES:
        raise PaymentError("Mata uang pembayaran tidak valid")


async def confirm_payment(
    s: AsyncSession,
    *,
    provider: str,
    event_id: str,
    order_public_id: str,
    amount: int,
    currency: str,
    raw: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> PaymentResult:
    now = now or utcnow()
    _validate_event(provider, event_id, amount, currency)
    payment = Payment(
        provider=provider,
        event_id=event_id,
        order_public_id=str(order_public_id)[:32],
        amount=amount,
        currency=currency,
        status=PaymentStatus.CONFIRMED,
        raw=raw,
        created_at=now,
    )
    try:
        async with s.begin_nested():
            s.add(payment)
            await s.flush()
    except IntegrityError:
        existing = await s.scalar(select(Payment).where(Payment.provider == provider, Payment.event_id == event_id))
        order = None
        if existing and existing.order_id:
            order = await s.scalar(select(Order).where(Order.id == existing.order_id))
        return PaymentResult(Outcome.DUPLICATE_EVENT, order, existing, deliver=False)

    order = await s.scalar(select(Order).where(Order.public_id == order_public_id).with_for_update(of=Order))
    if order is None:
        payment.status = PaymentStatus.ORPHAN
        await audit(s, f"provider:{provider}", "payment.orphan", "payment", event_id, {"order": order_public_id})
        return PaymentResult(Outcome.ORPHAN, None, payment)

    payment.order_id = order.id
    status = OrderStatus(order.status)

    if amount != order.total or currency != order.currency:
        payment.status = PaymentStatus.MISMATCH
        reason = f"amount_mismatch expected={order.total} {order.currency} got={amount} {currency}"
        if status in (OrderStatus.PENDING, OrderStatus.EXPIRED, OrderStatus.CANCELLED):
            order.status = ensure_transition(status, OrderStatus.NEEDS_REVIEW)
            order.review_reason = reason[:200]
            order.needs_refund = True
            await s.execute(
                update(StockItem)
                .where(StockItem.order_id == order.id, StockItem.status == StockStatus.RESERVED)
                .values(reserved_until=None)
            )
        else:
            payment.status = PaymentStatus.DUPLICATE_CHARGE
            order.needs_refund = True
        await audit(s, f"provider:{provider}", "payment.mismatch", "order", order.public_id, {"reason": reason})
        return PaymentResult(Outcome.NEEDS_REVIEW, order, payment)

    if status == OrderStatus.PENDING:
        order.status = OrderStatus.PAID
        order.paid_at = now
        order.provider = provider
        order.provider_ref = event_id
        await s.execute(
            update(StockItem)
            .where(StockItem.order_id == order.id, StockItem.status == StockStatus.RESERVED)
            .values(reserved_until=None)
        )
        await _ensure_delivery(s, order)
        await audit(s, f"provider:{provider}", "payment.confirmed", "order", order.public_id, {"event": event_id})
        return PaymentResult(Outcome.CONFIRMED, order, payment, deliver=True)

    if status == OrderStatus.EXPIRED:
        payment.status = PaymentStatus.LATE
        try:
            async with s.begin_nested():
                await _reserve_for_late_payment(s, order)
        except OutOfStock:
            order.status = ensure_transition(status, OrderStatus.NEEDS_REVIEW)
            order.review_reason = "paid_after_expiry_no_stock"
            order.needs_refund = True
            await audit(s, f"provider:{provider}", "payment.late_no_stock", "order", order.public_id)
            return PaymentResult(Outcome.NEEDS_REVIEW, order, payment)
        order.status = OrderStatus.PAID
        order.paid_at = now
        order.provider = provider
        order.provider_ref = event_id
        payment.status = PaymentStatus.CONFIRMED
        await _ensure_delivery(s, order)
        await audit(s, f"provider:{provider}", "payment.late_recovered", "order", order.public_id)
        return PaymentResult(Outcome.LATE_RECOVERED, order, payment, deliver=True)

    if status == OrderStatus.CANCELLED:
        payment.status = PaymentStatus.LATE
        order.status = ensure_transition(status, OrderStatus.NEEDS_REVIEW)
        order.review_reason = "paid_after_cancel"
        order.needs_refund = True
        await audit(s, f"provider:{provider}", "payment.after_cancel", "order", order.public_id)
        return PaymentResult(Outcome.NEEDS_REVIEW, order, payment)

    payment.status = PaymentStatus.DUPLICATE_CHARGE
    order.needs_refund = True
    await audit(s, f"provider:{provider}", "payment.duplicate_charge", "order", order.public_id, {"event": event_id})
    return PaymentResult(Outcome.DUPLICATE_CHARGE, order, payment)


async def approve_review(s: AsyncSession, public_id: str, actor: str) -> Order:
    order = await s.scalar(select(Order).where(Order.public_id == public_id).with_for_update(of=Order))
    if order is None:
        raise NotFoundError("Pesanan tidak ditemukan")
    if order.status != OrderStatus.NEEDS_REVIEW:
        raise InvalidTransition("Hanya pesanan needs_review yang bisa disetujui")
    paid = await s.scalar(
        select(Payment).where(Payment.order_id == order.id, Payment.status.in_(["mismatch", "late", "confirmed"]))
    )
    if paid is None:
        raise PaymentError("Tidak ada pembayaran yang bisa disetujui")
    if paid.currency != order.currency:
        raise PaymentError("Mata uang pembayaran berbeda dari pesanan")
    if paid.amount < order.total:
        raise PaymentError("Pembayaran kurang dari total pesanan")
    try:
        async with s.begin_nested():
            await _reserve_for_late_payment(s, order)
    except OutOfStock:
        raise PaymentError("Stok tidak lagi tersedia; lakukan refund") from None
    order.status = ensure_transition(order.status, OrderStatus.PAID)
    order.paid_at = utcnow()
    order.provider = paid.provider
    order.provider_ref = paid.event_id
    order.needs_refund = False
    order.review_reason = None
    paid.status = PaymentStatus.CONFIRMED
    await _ensure_delivery(s, order)
    await audit(s, actor, "order.approve_review", "order", order.public_id)
    return order


async def mark_refunded(s: AsyncSession, public_id: str, actor: str) -> Order:
    """Tandai refund SETELAH uang benar-benar dikembalikan oleh provider/admin."""
    order = await s.scalar(select(Order).where(Order.public_id == public_id).with_for_update(of=Order))
    if order is None:
        raise NotFoundError("Pesanan tidak ditemukan")
    order.status = ensure_transition(order.status, OrderStatus.REFUNDED)
    order.needs_refund = False
    await release_stock(s, order.id)
    payments = await s.scalars(select(Payment).where(Payment.order_id == order.id))
    for p in payments.all():
        if p.status in (PaymentStatus.CONFIRMED, PaymentStatus.MISMATCH, PaymentStatus.LATE):
            p.status = PaymentStatus.REFUNDED
    await audit(s, actor, "order.refunded", "order", order.public_id)
    return order


async def mark_duplicate_charge_refunded(s: AsyncSession, payment_id: int, actor: str) -> Payment:
    payment = await s.scalar(select(Payment).where(Payment.id == payment_id).with_for_update())
    if payment is None:
        raise NotFoundError("Pembayaran tidak ditemukan")
    if payment.status != PaymentStatus.DUPLICATE_CHARGE:
        raise InvalidTransition("Bukan pembayaran ganda")
    payment.status = PaymentStatus.REFUNDED
    await s.flush()
    if payment.order_id:
        order = await s.scalar(select(Order).where(Order.id == payment.order_id))
        if order is not None:
            others = await s.scalars(
                select(Payment.id).where(Payment.order_id == order.id, Payment.status == PaymentStatus.DUPLICATE_CHARGE)
            )
            if not others.all():
                order.needs_refund = False
    await audit(s, actor, "payment.duplicate_refunded", "payment", payment_id)
    return payment
