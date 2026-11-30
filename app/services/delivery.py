from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy import or_, select, update

from app.clock import utcnow
from app.config import Settings
from app.db import Database
from app.errors import DeliveryBlocked, DeliveryTransient
from app.models import Delivery, Order, StockItem, User
from app.services.audit import audit
from app.states import DeliveryStatus, OrderStatus, ProductKind, StockStatus

log = logging.getLogger("delivery")

BACKOFF_BASE_SECONDS = 30
BACKOFF_CAP_SECONDS = 3600


class Notifier(Protocol):
    async def send_message(self, tg_id: int, text: str) -> None: ...

    async def send_document(self, tg_id: int, file_id: str, caption: str) -> None: ...

    async def alert_admins(self, text: str) -> None: ...


@dataclass
class DeliveryResult:
    status: str
    order_public_id: str | None = None


def backoff_seconds(attempts: int) -> int:
    return min(BACKOFF_BASE_SECONDS * (2 ** max(attempts - 1, 0)), BACKOFF_CAP_SECONDS)


async def _claim(db: Database, order_id: int, settings: Settings, now: datetime) -> bool:
    """Ambil sewa pengiriman secara atomik agar dua worker tidak mengirim bersamaan."""
    async with db.begin() as s:
        result = await s.execute(
            update(Delivery)
            .where(
                Delivery.order_id == order_id,
                Delivery.status.in_([DeliveryStatus.PENDING, DeliveryStatus.FAILED, DeliveryStatus.SENDING]),
                or_(Delivery.next_attempt_at.is_(None), Delivery.next_attempt_at <= now),
            )
            .values(
                status=DeliveryStatus.SENDING,
                attempts=Delivery.attempts + 1,
                next_attempt_at=now + timedelta(seconds=settings.delivery_lease_seconds),
            )
        )
        return result.rowcount == 1


def _compose(order: Order, secrets_by_product: dict[int, list[str]], products_payload: dict[int, str | None]):
    texts: list[str] = [f"🎉 Pesanan {order.public_id} sudah dibayar. Terima kasih! 🙏"]
    files: list[tuple[str, str]] = []
    manual = False
    for line in order.lines:
        header = f"\n{ {"key": "🔑", "link": "🔗", "file": "📄"}.get(line.kind, "🛠️") } {line.name} x{line.qty}"
        if line.kind == ProductKind.KEY:
            secrets = secrets_by_product.get(line.product_id, [])
            texts.append(header + ":\n" + "\n".join(f"{i}. {sec}" for i, sec in enumerate(secrets, 1)))
        elif line.kind == ProductKind.LINK:
            texts.append(f"{header}:\n{products_payload.get(line.product_id) or '-'}")
        elif line.kind == ProductKind.FILE:
            files.append((products_payload.get(line.product_id) or "", f"{line.name} ({order.public_id})"))
            texts.append(f"{header}: file dikirim terpisah.")
        else:
            manual = True
            texts.append(f"{header}: admin akan menghubungi Anda untuk penyerahan.")
    return "\n".join(texts), files, manual


async def deliver_order(
    db: Database, notifier: Notifier, settings: Settings, order_id: int, *, now: datetime | None = None
) -> DeliveryResult:
    now = now or utcnow()
    if not await _claim(db, order_id, settings, now):
        return DeliveryResult("skipped")

    async with db.begin() as s:
        order = await s.scalar(select(Order).where(Order.id == order_id))
        delivery = await s.scalar(select(Delivery).where(Delivery.order_id == order_id))
        if order is None or delivery is None:
            return DeliveryResult("missing")
        if order.status not in (OrderStatus.PAID, OrderStatus.FULFILLED) or delivery.status == DeliveryStatus.SENT:
            delivery.status = DeliveryStatus.SENT if delivery.status == DeliveryStatus.SENT else DeliveryStatus.PENDING
            return DeliveryResult("not_payable", order.public_id)
        tg_id = (await s.scalar(select(User.tg_id).where(User.id == order.user_id))) or 0
        secrets: dict[int, list[str]] = {}
        item_ids: list[int] = []
        for row in (
            await s.scalars(
                select(StockItem)
                .where(StockItem.order_id == order.id, StockItem.status.in_([StockStatus.RESERVED, StockStatus.SOLD]))
                .order_by(StockItem.id)
            )
        ).all():
            secrets.setdefault(row.product_id, []).append(row.secret)
            item_ids.append(row.id)
        from app.models import Product

        payloads = {
            p.id: p.payload
            for p in (await s.scalars(select(Product).where(Product.id.in_([ln.product_id for ln in order.lines])))).all()
        }
        text, files, manual = _compose(order, secrets, payloads)
        public_id = order.public_id

    short = [ln for ln in order.lines if ln.kind == ProductKind.KEY and len(secrets.get(ln.product_id, [])) < ln.qty]
    if short:
        async with db.begin() as s:
            d = await s.scalar(select(Delivery).where(Delivery.order_id == order_id))
            d.status = DeliveryStatus.FAILED
            d.last_error = "stock_missing"
            d.next_attempt_at = None
        await notifier.alert_admins(f"Pengiriman {public_id} gagal: item stok tidak lengkap. Perlu tindakan manual.")
        return DeliveryResult("failed", public_id)

    try:
        await notifier.send_message(tg_id, text)
        for file_id, caption in files:
            await notifier.send_document(tg_id, file_id, caption)
    except DeliveryBlocked:
        async with db.begin() as s:
            d = await s.scalar(select(Delivery).where(Delivery.order_id == order_id))
            d.status = DeliveryStatus.BLOCKED
            d.last_error = "user_blocked_bot"
            d.next_attempt_at = None
            u = await s.scalar(select(User).where(User.tg_id == tg_id))
            if u:
                u.blocked_bot = True
            await audit(s, "system", "delivery.blocked", "order", public_id)
        await notifier.alert_admins(f"Pengiriman {public_id} tertahan: pembeli memblokir bot. Hubungi pembeli.")
        return DeliveryResult("blocked", public_id)
    except DeliveryTransient as exc:
        async with db.begin() as s:
            d = await s.scalar(select(Delivery).where(Delivery.order_id == order_id))
            d.last_error = str(exc)[:300]
            if d.attempts >= settings.delivery_max_attempts:
                d.status = DeliveryStatus.FAILED
                d.next_attempt_at = None
                give_up = True
            else:
                d.status = DeliveryStatus.FAILED
                d.next_attempt_at = utcnow() + timedelta(seconds=backoff_seconds(d.attempts))
                give_up = False
        if give_up:
            await notifier.alert_admins(f"Pengiriman {public_id} gagal setelah beberapa percobaan. Perlu tindakan manual.")
        return DeliveryResult("failed" if give_up else "retry", public_id)

    async with db.begin() as s:
        d = await s.scalar(select(Delivery).where(Delivery.order_id == order_id))
        d.status = DeliveryStatus.SENT
        d.sent_at = utcnow()
        d.last_error = None
        d.next_attempt_at = None
        if item_ids:
            await s.execute(
                update(StockItem).where(StockItem.id.in_(item_ids)).values(status=StockStatus.SOLD, reserved_until=None)
            )
        o = await s.scalar(select(Order).where(Order.id == order_id).with_for_update(of=Order))
        if not manual and o.status == OrderStatus.PAID:
            o.status = OrderStatus.FULFILLED
            o.fulfilled_at = utcnow()
        await audit(s, "system", "delivery.sent", "order", public_id)
    return DeliveryResult("sent", public_id)


async def run_pending_deliveries(
    db: Database, notifier: Notifier, settings: Settings, *, now: datetime | None = None, limit: int = 50
) -> int:
    now = now or utcnow()
    async with db.session() as s:
        ids = (
            await s.scalars(
                select(Delivery.order_id)
                .where(
                    Delivery.status.in_([DeliveryStatus.PENDING, DeliveryStatus.FAILED, DeliveryStatus.SENDING]),
                    or_(Delivery.next_attempt_at.is_(None), Delivery.next_attempt_at <= now),
                    Delivery.attempts < settings.delivery_max_attempts,
                )
                .order_by(Delivery.id)
                .limit(limit)
            )
        ).all()
    done = 0
    for oid in ids:
        try:
            result = await deliver_order(db, notifier, settings, oid, now=now)
        except Exception:
            log.exception("deliver_order gagal order_id=%s", oid)
            continue
        if result.status == "sent":
            done += 1
    return done
