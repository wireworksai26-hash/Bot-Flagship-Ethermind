from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping, Protocol

from app.models import Order, Payment


@dataclass
class Charge:
    provider: str
    reference: str
    amount: int
    currency: str
    instructions: str
    qr_payload: str | None = None
    expires_at: datetime | None = None


@dataclass
class WebhookEvent:
    provider: str
    event_id: str
    order_public_id: str
    amount: int
    currency: str
    status: str
    raw: dict[str, Any] = field(default_factory=dict)


class PaymentProvider(Protocol):
    name: str
    currencies: tuple[str, ...]
    supports_webhook: bool

    async def create_charge(self, order: Order) -> Charge: ...

    def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent: ...

    async def refund(self, payment: Payment, *, tg_id: int | None = None) -> None: ...
