from __future__ import annotations

import json
from typing import Any, Mapping

from app.errors import BadSignature, PaymentError
from app.models import Order, Payment
from app.payments.base import Charge, WebhookEvent
from app.security import verify_signed_payload
from app.util import format_idr, is_strict_int

VALID_STATUSES = {"paid", "failed", "expired"}


class SignedWebhookProvider:
    """Provider generik: gateway QRIS apa pun yang bisa mengirim webhook JSON bertanda tangan HMAC.

    Header: X-Timestamp (detik epoch) dan X-Signature (hex HMAC-SHA256 dari "<timestamp>.<body>").
    Body: {"event_id", "order_id", "amount", "currency", "status"}.
    Adapter gateway nyata (Midtrans, Pakasir, dll.) cukup memetakan format mereka ke WebhookEvent.
    """

    supports_webhook = True
    currencies = ("IDR",)

    def __init__(self, name: str, secret: str, tolerance_seconds: int):
        self.name = name
        self._secret = secret
        self._tolerance = tolerance_seconds

    async def create_charge(self, order: Order) -> Charge:
        if order.currency != "IDR":
            raise PaymentError("Provider ini hanya mendukung IDR")
        return Charge(
            provider=self.name,
            reference=order.public_id,
            amount=order.total,
            currency="IDR",
            instructions=f"Bayar tepat {format_idr(order.total)} lewat QRIS sebelum pesanan kedaluwarsa.",
            qr_payload=f"ETHERMIND|{self.name}|{order.public_id}|{order.total}",
            expires_at=order.expires_at,
        )

    def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent:
        h = {k.lower(): v for k, v in headers.items()}
        verify_signed_payload(
            self._secret, h.get("x-timestamp"), h.get("x-signature"), body, tolerance=self._tolerance
        )
        try:
            data: Any = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise BadSignature("Body webhook bukan JSON") from None
        if not isinstance(data, dict):
            raise PaymentError("Body webhook tidak valid")
        event_id, order_id = data.get("event_id"), data.get("order_id")
        amount, currency, status = data.get("amount"), data.get("currency"), data.get("status")
        if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 128:
            raise PaymentError("event_id tidak valid")
        if not isinstance(order_id, str) or not order_id.strip() or len(order_id) > 32:
            raise PaymentError("order_id tidak valid")
        if not is_strict_int(amount) or amount <= 0:
            raise PaymentError("amount harus bilangan bulat positif")
        if currency != "IDR":
            raise PaymentError("currency tidak valid")
        if status not in VALID_STATUSES:
            raise PaymentError("status tidak valid")
        return WebhookEvent(
            provider=self.name,
            event_id=event_id,
            order_public_id=order_id,
            amount=amount,
            currency=currency,
            status=status,
            raw={k: data[k] for k in ("event_id", "order_id", "amount", "currency", "status")},
        )

    async def refund(self, payment: Payment, *, tg_id: int | None = None) -> None:
        raise PaymentError("Refund provider ini dilakukan manual di dashboard gateway", code="manual_refund")
