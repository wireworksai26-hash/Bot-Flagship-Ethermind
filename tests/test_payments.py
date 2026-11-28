import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.clock import utcnow
from app.errors import InvalidTransition, PaymentError
from app.models import Delivery, Order, Payment, StockItem, User
from app.services import orders as osvc
from app.services.catalog import available_stock
from app.services.orders import ItemRequest
from app.services.payments import Outcome, approve_review, confirm_payment, mark_duplicate_charge_refunded, mark_refunded
from app.states import OrderStatus, PaymentStatus, StockStatus


async def _order(db, settings, uid, items, currency="IDR"):
    async with db.begin() as s:
        user = await s.get(User, uid)
        o = await osvc.create_order(s, settings, user, items, currency)
        return o.public_id, o.total


async def _pay(db, pid, amount, event="EV-1", currency="IDR", provider="qris", now=None):
    async with db.begin() as s:
        return await confirm_payment(
            s, provider=provider, event_id=event, order_public_id=pid, amount=amount, currency=currency, now=now
        )


async def _order_row(db, pid):
    async with db.session() as s:
        return await osvc.get_order(s, pid)


async def test_valid_payment_marks_paid_and_creates_delivery(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 1)])
    res = await _pay(db, pid, total)
    assert res.outcome == Outcome.CONFIRMED and res.deliver
    order = await _order_row(db, pid)
    assert order.status == OrderStatus.PAID and order.paid_at and order.provider == "qris"
    async with db.session() as s:
        assert (await s.scalar(select(Delivery).where(Delivery.order_id == order.id))) is not None
        item = await s.scalar(select(StockItem).where(StockItem.order_id == order.id))
        assert item.status == StockStatus.RESERVED and item.reserved_until is None


async def test_duplicate_webhook_is_idempotent(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    first = await _pay(db, pid, total)
    second = await _pay(db, pid, total)
    assert first.outcome == Outcome.CONFIRMED
    assert second.outcome == Outcome.DUPLICATE_EVENT and not second.deliver
    async with db.session() as s:
        assert len((await s.scalars(select(Payment))).all()) == 1
        assert len((await s.scalars(select(Delivery))).all()) == 1


async def test_same_event_concurrently_confirms_once(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    results = await asyncio.gather(*(_pay(db, pid, total) for _ in range(6)))
    assert sum(r.outcome == Outcome.CONFIRMED for r in results) == 1
    assert sum(r.outcome == Outcome.DUPLICATE_EVENT for r in results) == 5


async def test_different_events_same_order_concurrently_one_confirmed_rest_flagged(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    results = await asyncio.gather(*(_pay(db, pid, total, event=f"EV-{i}") for i in range(4)))
    assert sum(r.outcome == Outcome.CONFIRMED for r in results) == 1
    assert sum(r.outcome == Outcome.DUPLICATE_CHARGE for r in results) == 3
    order = await _order_row(db, pid)
    assert order.status == OrderStatus.PAID and order.needs_refund


@pytest.mark.parametrize("delta", [-1, 1, -50_000])
async def test_amount_mismatch_goes_to_review_not_delivered(db, settings, seeded, delta):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 1)])
    res = await _pay(db, pid, total + delta)
    assert res.outcome == Outcome.NEEDS_REVIEW and not res.deliver
    order = await _order_row(db, pid)
    assert order.status == OrderStatus.NEEDS_REVIEW and order.needs_refund
    assert "amount_mismatch" in order.review_reason
    async with db.session() as s:
        assert (await s.scalar(select(Delivery).where(Delivery.order_id == order.id))) is None
        item = await s.scalar(select(StockItem).where(StockItem.order_id == order.id))
        assert item.status == StockStatus.RESERVED and item.reserved_until is None


async def test_currency_mismatch_goes_to_review(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    res = await _pay(db, pid, total, currency="XTR")
    assert res.outcome == Outcome.NEEDS_REVIEW


async def test_unknown_order_recorded_as_orphan(db, settings, seeded):
    res = await _pay(db, "ETH-NOPE0000", 10_000)
    assert res.outcome == Outcome.ORPHAN
    async with db.session() as s:
        assert (await s.scalar(select(Payment))).status == PaymentStatus.ORPHAN


@pytest.mark.parametrize(
    "amount,currency,event",
    [(0, "IDR", "E"), (-5, "IDR", "E"), (True, "IDR", "E"), (10.5, "IDR", "E"), (100, "USD", "E"), (100, "IDR", ""), (100, "IDR", "x" * 200)],
)
async def test_invalid_payment_input_rejected(db, settings, seeded, amount, currency, event):
    pid, _ = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    with pytest.raises(PaymentError):
        await _pay(db, pid, amount, event=event, currency=currency)


async def test_late_payment_after_expiry_recovers_when_stock_still_free(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 2)])
    async with db.begin() as s:
        await osvc.expire_orders(s, now=utcnow() + timedelta(hours=1))
    res = await _pay(db, pid, total)
    assert res.outcome == Outcome.LATE_RECOVERED and res.deliver
    order = await _order_row(db, pid)
    assert order.status == OrderStatus.PAID
    async with db.session() as s:
        items = (await s.scalars(select(StockItem).where(StockItem.order_id == order.id))).all()
        assert len(items) == 2 and all(i.status == StockStatus.RESERVED for i in items)
        assert await available_stock(s, seeded["key"]) == 1


async def test_late_payment_without_stock_needs_review_and_refund(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 3)])
    async with db.begin() as s:
        await osvc.expire_orders(s, now=utcnow() + timedelta(hours=1))
    await _order(db, settings, seeded["u2"], [ItemRequest(seeded["key"], 3)])
    res = await _pay(db, pid, total)
    assert res.outcome == Outcome.NEEDS_REVIEW and not res.deliver
    order = await _order_row(db, pid)
    assert order.status == OrderStatus.NEEDS_REVIEW and order.needs_refund
    assert order.review_reason == "paid_after_expiry_no_stock"
    async with db.session() as s:
        items = (await s.scalars(select(StockItem).where(StockItem.order_id == order.id))).all()
        assert items == []


async def test_payment_after_cancel_flags_refund(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    async with db.begin() as s:
        await osvc.cancel_order(s, pid, await s.get(User, seeded["u1"]))
    res = await _pay(db, pid, total)
    assert res.outcome == Outcome.NEEDS_REVIEW
    order = await _order_row(db, pid)
    assert order.review_reason == "paid_after_cancel" and order.needs_refund


async def test_second_charge_after_paid_is_duplicate_charge(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    await _pay(db, pid, total, event="A")
    res = await _pay(db, pid, total, event="B")
    assert res.outcome == Outcome.DUPLICATE_CHARGE
    order = await _order_row(db, pid)
    assert order.status == OrderStatus.PAID and order.needs_refund
    async with db.begin() as s:
        dup = await s.scalar(select(Payment).where(Payment.event_id == "B"))
        assert dup.status == PaymentStatus.DUPLICATE_CHARGE
        await mark_duplicate_charge_refunded(s, dup.id, "admin")
    assert (await _order_row(db, pid)).needs_refund is False


async def test_admin_approves_overpaid_review_then_delivers(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 1)])
    await _pay(db, pid, total + 5_000)
    async with db.begin() as s:
        order = await approve_review(s, pid, "admin")
        assert order.status == OrderStatus.PAID and not order.needs_refund
    async with db.session() as s:
        assert (await s.scalar(select(Delivery).where(Delivery.order_id == order.id))) is not None


async def test_cannot_approve_underpaid_review(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    await _pay(db, pid, total - 1)
    async with db.begin() as s:
        with pytest.raises(PaymentError):
            await approve_review(s, pid, "admin")


async def test_approve_requires_needs_review_state(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    async with db.begin() as s:
        with pytest.raises(InvalidTransition):
            await approve_review(s, pid, "admin")


async def test_refund_releases_unsold_stock_and_is_terminal(db, settings, seeded):
    pid, total = await _order(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 2)])
    await _pay(db, pid, total + 1)
    async with db.begin() as s:
        order = await mark_refunded(s, pid, "admin")
        assert order.status == OrderStatus.REFUNDED
    async with db.session() as s:
        assert await available_stock(s, seeded["key"]) == 3
        assert (await s.scalar(select(Payment))).status == PaymentStatus.REFUNDED
    async with db.begin() as s:
        with pytest.raises(InvalidTransition):
            await mark_refunded(s, pid, "admin")
