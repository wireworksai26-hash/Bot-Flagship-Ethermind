from __future__ import annotations

from typing import Awaitable, Callable, Mapping

from app.errors import PaymentError
from app.models import Order, Payment
from app.payments.base import Charge, WebhookEvent

RefundFn = Callable[[int, str], Awaitable[None]]


class StarsProvider:
    """Telegram Stars (XTR). Pembayaran terjadi di dalam Telegram lewat invoice; tidak ada webhook HTTP."""

    name = "stars"
    currencies = ("XTR",)
    supports_webhook = False

    def __init__(self, refund_fn: RefundFn | None = None):
        self._refund_fn = refund_fn

    async def create_charge(self, order: Order) -> Charge:
        if order.currency != "XTR":
            raise PaymentError("Stars hanya untuk pesanan XTR")
        return Charge(
            provider=self.name,
            reference=order.public_id,
            amount=order.total,
            currency="XTR",
            instructions=f"Bayar {order.total} Stars lewat tagihan Telegram.",
            qr_payload=None,
            expires_at=order.expires_at,
        )

    def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent:
        raise PaymentError("Stars tidak memakai webhook HTTP")

    async def refund(self, payment: Payment, *, tg_id: int | None = None) -> None:
        if self._refund_fn is None or tg_id is None:
            raise PaymentError("Refund Stars membutuhkan bot aktif", code="refund_unavailable")
        await self._refund_fn(tg_id, payment.event_id)
