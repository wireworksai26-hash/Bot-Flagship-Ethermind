from __future__ import annotations

from enum import StrEnum

from app.errors import InvalidTransition


class OrderStatus(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    FULFILLED = "fulfilled"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    NEEDS_REVIEW = "needs_review"
    REFUNDED = "refunded"


OPEN_STATUSES = (OrderStatus.PENDING,)

TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PENDING: frozenset(
        {OrderStatus.PAID, OrderStatus.EXPIRED, OrderStatus.CANCELLED, OrderStatus.NEEDS_REVIEW}
    ),
    OrderStatus.PAID: frozenset({OrderStatus.FULFILLED, OrderStatus.REFUNDED, OrderStatus.NEEDS_REVIEW}),
    OrderStatus.FULFILLED: frozenset({OrderStatus.REFUNDED}),
    OrderStatus.EXPIRED: frozenset({OrderStatus.PAID, OrderStatus.NEEDS_REVIEW}),
    OrderStatus.CANCELLED: frozenset({OrderStatus.NEEDS_REVIEW}),
    OrderStatus.NEEDS_REVIEW: frozenset({OrderStatus.PAID, OrderStatus.REFUNDED, OrderStatus.CANCELLED}),
    OrderStatus.REFUNDED: frozenset(),
}


def ensure_transition(old: OrderStatus | str, new: OrderStatus | str) -> OrderStatus:
    old_s, new_s = OrderStatus(old), OrderStatus(new)
    if new_s not in TRANSITIONS[old_s]:
        raise InvalidTransition(f"Status {old_s.value} tidak bisa menjadi {new_s.value}")
    return new_s


class ProductKind(StrEnum):
    FILE = "file"
    KEY = "key"
    LINK = "link"
    MANUAL = "manual"


class StockStatus(StrEnum):
    AVAILABLE = "available"
    RESERVED = "reserved"
    SOLD = "sold"


class PaymentStatus(StrEnum):
    CONFIRMED = "confirmed"
    MISMATCH = "mismatch"
    DUPLICATE_CHARGE = "duplicate_charge"
    LATE = "late"
    ORPHAN = "orphan"
    REFUNDED = "refunded"


class DeliveryStatus(StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    BLOCKED = "blocked"


class ServiceStatus(StrEnum):
    NEW = "new"
    QUOTED = "quoted"
    ACCEPTED = "accepted"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    CANCELLED = "cancelled"


SERVICE_TRANSITIONS: dict[ServiceStatus, frozenset[ServiceStatus]] = {
    ServiceStatus.NEW: frozenset({ServiceStatus.QUOTED, ServiceStatus.ACCEPTED, ServiceStatus.CANCELLED}),
    ServiceStatus.QUOTED: frozenset({ServiceStatus.ACCEPTED, ServiceStatus.CANCELLED}),
    ServiceStatus.ACCEPTED: frozenset({ServiceStatus.IN_PROGRESS, ServiceStatus.CANCELLED}),
    ServiceStatus.IN_PROGRESS: frozenset({ServiceStatus.DONE, ServiceStatus.CANCELLED}),
    ServiceStatus.DONE: frozenset(),
    ServiceStatus.CANCELLED: frozenset(),
}

CURRENCIES = ("IDR", "XTR")
