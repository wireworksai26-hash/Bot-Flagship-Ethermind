from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

import httpx

from app.clock import utcnow
from app.errors import BadSignature, PaymentError
from app.models import Order, Payment
from app.payments.base import Charge, WebhookEvent
from app.security import constant_time_equals
from app.util import format_idr

log = logging.getLogger("midtrans")

PAID_STATUSES = {"settlement", "capture"}
FAILED_STATUSES = {"cancel", "deny", "failure"}


class MidtransQrisProvider:
    """QRIS lewat Midtrans Core API.

    Dibuat dari dokumentasi resmi Midtrans (charge `payment_type=qris`, notifikasi HTTP dengan
    `signature_key = SHA512(order_id + status_code + gross_amount + server_key)`).
    Belum diuji ke sandbox sungguhan; diuji memakai transport HTTP tiruan.
    """

    name = "midtrans"
    currencies = ("IDR",)
    supports_webhook = True

    def __init__(
        self,
        server_key: str,
        base_url: str = "https://api.sandbox.midtrans.com",
        *,
        acquirer: str = "gopay",
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        if not server_key:
            raise ValueError("server_key Midtrans wajib diisi")
        self._key = server_key
        self._base = base_url.rstrip("/")
        self._acquirer = acquirer
        self._timeout = timeout
        self._transport = transport

    def _auth_header(self) -> str:
        return "Basic " + base64.b64encode(f"{self._key}:".encode()).decode()

    async def create_charge(self, order: Order) -> Charge:
        if order.currency != "IDR":
            raise PaymentError("Midtrans QRIS hanya mendukung IDR")
        remaining = (order.expires_at - utcnow()).total_seconds()
        body = {
            "payment_type": "qris",
            "transaction_details": {"order_id": order.public_id, "gross_amount": order.total},
            "qris": {"acquirer": self._acquirer},
            "custom_expiry": {"expiry_duration": max(1, math.ceil(remaining / 60)), "unit": "minute"},
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                resp = await client.post(
                    f"{self._base}/v2/charge",
                    json=body,
                    headers={"Authorization": self._auth_header(), "Accept": "application/json"},
                )
        except httpx.HTTPError as exc:
            raise PaymentError("Gateway pembayaran tidak dapat dihubungi", code="gateway_unavailable") from exc
        try:
            data: Any = resp.json()
        except ValueError:
            raise PaymentError("Respons gateway tidak valid", code="gateway_error") from None
        if not isinstance(data, dict):
            raise PaymentError("Respons gateway tidak valid", code="gateway_error")
        status_code = str(data.get("status_code", resp.status_code))
        if status_code not in ("200", "201"):
            log.warning("Midtrans menolak charge %s: %s %s", order.public_id, status_code, data.get("status_message"))
            if status_code == "406":
                raise PaymentError("Tagihan untuk pesanan ini sudah ada di gateway", code="duplicate_order")
            raise PaymentError("Gateway menolak pembuatan tagihan", code="gateway_rejected")
        qr = data.get("qr_string")
        if not isinstance(qr, str) or not qr:
            raise PaymentError("Gateway tidak mengembalikan kode QR", code="gateway_error")
        return Charge(
            provider=self.name,
            reference=str(data.get("transaction_id") or order.public_id)[:128],
            amount=order.total,
            currency="IDR",
            instructions=f"Scan QRIS dengan aplikasi bank atau e-wallet, bayar tepat {format_idr(order.total)}.",
            qr_payload=qr,
            expires_at=order.expires_at,
        )

    def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent:
        try:
            data: Any = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise PaymentError("Body notifikasi bukan JSON") from None
        if not isinstance(data, dict):
            raise PaymentError("Body notifikasi tidak valid")
        required = ("order_id", "status_code", "gross_amount", "signature_key", "transaction_status", "transaction_id")
        values = {k: data.get(k) for k in required}
        if not all(isinstance(v, str) and v for v in values.values()):
            raise PaymentError("Field notifikasi tidak lengkap")
        expected = hashlib.sha512(
            (values["order_id"] + values["status_code"] + values["gross_amount"] + self._key).encode()
        ).hexdigest()
        if not constant_time_equals(expected, values["signature_key"].strip().lower()):
            raise BadSignature()
        try:
            amount_dec = Decimal(values["gross_amount"])
        except InvalidOperation:
            raise PaymentError("gross_amount tidak valid") from None
        if not amount_dec.is_finite() or amount_dec != amount_dec.to_integral_value() or amount_dec <= 0:
            raise PaymentError("gross_amount harus bilangan bulat positif")
        currency = data.get("currency", "IDR")
        if currency != "IDR":
            raise PaymentError("Mata uang notifikasi tidak valid")
        raw_status = values["transaction_status"]
        fraud = data.get("fraud_status")
        if raw_status in PAID_STATUSES:
            status = "paid" if fraud in (None, "accept") else "pending"
        elif raw_status == "expire":
            status = "expired"
        elif raw_status in FAILED_STATUSES:
            status = "failed"
        else:
            status = "pending"
        return WebhookEvent(
            provider=self.name,
            event_id=f"{values['transaction_id']}:{raw_status}"[:128],
            order_public_id=values["order_id"][:32],
            amount=int(amount_dec),
            currency="IDR",
            status=status,
            raw={k: data.get(k) for k in ("transaction_id", "transaction_status", "status_code", "gross_amount", "order_id", "fraud_status", "settlement_time")},
        )

    async def refund(self, payment: Payment, *, tg_id: int | None = None) -> None:
        raise PaymentError("Refund Midtrans dilakukan dari dashboard Midtrans", code="manual_refund")
