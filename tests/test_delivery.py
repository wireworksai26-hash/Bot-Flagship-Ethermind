import asyncio
from datetime import timedelta

from sqlalchemy import select

from app.clock import utcnow
from app.errors import DeliveryBlocked, DeliveryTransient
from app.models import Delivery, Order, StockItem, User
from app.services import orders as osvc
from app.services.delivery import backoff_seconds, deliver_order, run_pending_deliveries
from app.services.orders import ItemRequest
from app.services.payments import confirm_payment
from app.states import DeliveryStatus, OrderStatus, StockStatus


async def _paid(db, settings, uid, items, event="EV"):
    async with db.begin() as s:
        user = await s.get(User, uid)
        order = await osvc.create_order(s, settings, user, items, "IDR")
        res = await confirm_payment(
            s, provider="qris", event_id=event, order_public_id=order.public_id, amount=order.total, currency="IDR"
        )
        return res.order.id, order.public_id


async def _state(db, oid):
    async with db.session() as s:
        order = await s.get(Order, oid)
        delivery = await s.scalar(select(Delivery).where(Delivery.order_id == oid))
        items = (await s.scalars(select(StockItem).where(StockItem.order_id == oid))).all()
        return order, delivery, items


async def test_successful_delivery_fulfils_and_marks_stock_sold(db, settings, seeded, notifier):
    oid, pid = await _paid(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 2), ItemRequest(seeded["link"], 1)])
    result = await deliver_order(db, notifier, settings, oid)
    assert result.status == "sent"
    order, delivery, items = await _state(db, oid)
    assert order.status == OrderStatus.FULFILLED and order.fulfilled_at
    assert delivery.status == DeliveryStatus.SENT and delivery.sent_at
    assert all(i.status == StockStatus.SOLD for i in items)
    tg, text = notifier.messages[0]
    assert tg == seeded["tg1"] and "KEY-AAA" in text and "KEY-BBB" in text and "https://example.com/ebook" in text


async def test_delivery_is_not_sent_twice(db, settings, seeded, notifier):
    oid, _ = await _paid(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 1)])
    await deliver_order(db, notifier, settings, oid)
    again = await deliver_order(db, notifier, settings, oid)
    assert again.status == "skipped"
    assert len(notifier.messages) == 1


async def test_concurrent_delivery_workers_send_once(db, settings, seeded, notifier):
    oid, _ = await _paid(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 1)])
    results = await asyncio.gather(*(deliver_order(db, notifier, settings, oid) for _ in range(5)))
    assert sum(r.status == "sent" for r in results) == 1
    assert len(notifier.messages) == 1


async def test_file_product_sent_as_document(db, settings, seeded, notifier):
    oid, pid = await _paid(db, settings, seeded["u1"], [ItemRequest(seeded["file"], 1)])
    await deliver_order(db, notifier, settings, oid)
    assert notifier.documents[0][:2] == (seeded["tg1"], "FILE_ID_123")


async def test_manual_product_stays_paid_until_admin_fulfils(db, settings, seeded, notifier):
    oid, _ = await _paid(db, settings, seeded["u1"], [ItemRequest(seeded["manual"], 1)])
    result = await deliver_order(db, notifier, settings, oid)
    assert result.status == "sent"
    order, delivery, _ = await _state(db, oid)
    assert order.status == OrderStatus.PAID and delivery.status == DeliveryStatus.SENT
    assert "admin akan menghubungi" in notifier.messages[0][1]


async def test_transient_failure_retries_with_backoff_then_succeeds(db, settings, seeded, notifier):
    oid, _ = await _paid(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 1)])
    notifier.fail_next = [DeliveryTransient("timeout")]
    first = await deliver_order(db, notifier, settings, oid)
    assert first.status == "retry"
    order, delivery, items = await _state(db, oid)
    assert delivery.status == DeliveryStatus.FAILED and delivery.attempts == 1 and delivery.next_attempt_at
    assert order.status == OrderStatus.PAID and items[0].status == StockStatus.RESERVED
    early = await deliver_order(db, notifier, settings, oid)
    assert early.status == "skipped"
    later = utcnow() + timedelta(seconds=backoff_seconds(1) + 5)
    done = await run_pending_deliveries(db, notifier, settings, now=later)
    assert done == 1
    order, delivery, _ = await _state(db, oid)
    assert order.status == OrderStatus.FULFILLED and delivery.attempts == 2


async def test_gives_up_after_max_attempts_and_alerts_admin(db, settings, seeded, notifier):
    s2 = settings.model_copy(update={"delivery_max_attempts": 2})
    oid, pid = await _paid(db, s2, seeded["u1"], [ItemRequest(seeded["key"], 1)])
    t = utcnow()
    notifier.fail_next = [DeliveryTransient("x"), DeliveryTransient("y")]
    r1 = await deliver_order(db, notifier, s2, oid, now=t)
    r2 = await deliver_order(db, notifier, s2, oid, now=t + timedelta(hours=1))
    assert (r1.status, r2.status) == ("retry", "failed")
    assert any(pid in a for a in notifier.alerts)
    _, delivery, _ = await _state(db, oid)
    assert delivery.status == DeliveryStatus.FAILED and delivery.next_attempt_at is None
    assert await run_pending_deliveries(db, notifier, s2, now=t + timedelta(days=1)) == 0


async def test_user_blocked_bot_marks_blocked_and_alerts(db, settings, seeded, notifier):
    oid, pid = await _paid(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 1)])
    notifier.fail_next = [DeliveryBlocked()]
    result = await deliver_order(db, notifier, settings, oid)
    assert result.status == "blocked"
    order, delivery, items = await _state(db, oid)
    assert delivery.status == DeliveryStatus.BLOCKED and order.status == OrderStatus.PAID
    assert items[0].status == StockStatus.RESERVED
    async with db.session() as s:
        assert (await s.get(User, seeded["u1"])).blocked_bot is True
    assert any(pid in a for a in notifier.alerts)


async def test_unpaid_order_is_never_delivered(db, settings, seeded, notifier):
    async with db.begin() as s:
        user = await s.get(User, seeded["u1"])
        order = await osvc.create_order(s, settings, user, [ItemRequest(seeded["link"], 1)], "IDR")
        s.add(Delivery(order_id=order.id, status=DeliveryStatus.PENDING))
        oid = order.id
    result = await deliver_order(db, notifier, settings, oid)
    assert result.status == "not_payable"
    assert notifier.messages == []


async def test_missing_stock_items_blocks_delivery_and_alerts(db, settings, seeded, notifier):
    oid, pid = await _paid(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 2)])
    async with db.begin() as s:
        item = (await s.scalars(select(StockItem).where(StockItem.order_id == oid))).first()
        await s.delete(item)
    result = await deliver_order(db, notifier, settings, oid)
    assert result.status == "failed"
    assert notifier.messages == [] and any("stok" in a.lower() for a in notifier.alerts)


async def test_expired_lease_is_reclaimed_after_worker_crash(db, settings, seeded, notifier):
    oid, _ = await _paid(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 1)])
    async with db.begin() as s:
        d = await s.scalar(select(Delivery).where(Delivery.order_id == oid))
        d.status = DeliveryStatus.SENDING
        d.attempts = 1
        d.next_attempt_at = utcnow() + timedelta(seconds=30)
    assert (await deliver_order(db, notifier, settings, oid)).status == "skipped"
    later = utcnow() + timedelta(seconds=settings.delivery_lease_seconds + 5)
    assert (await deliver_order(db, notifier, settings, oid, now=later)).status == "sent"


def test_backoff_grows_and_caps():
    values = [backoff_seconds(n) for n in range(1, 12)]
    assert values[0] == 30 and values == sorted(values) and values[-1] == 3600
