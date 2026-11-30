"""QRIS statis milik merchant -> QRIS dinamis per pesanan, tanpa payment gateway.

QRIS memakai format EMVCo (TLV: tag 2 digit, panjang 2 digit, nilai). QR statis dari merchant diubah menjadi dinamis:
tag 01 dari "11" (statis) menjadi "12" (dinamis), nominal disisipkan di tag 54, lalu CRC16 (tag 63) dihitung ulang.

Tidak ada konfirmasi otomatis: tidak ada gateway yang memberi tahu bot bahwa pembeli sudah bayar. Admin mencocokkan
mutasi di aplikasi merchant lalu menandai lunas (`/bayar KODE` di bot atau POST /orders/{id}/mark-paid).
"""
from __future__ import annotations

from typing import Mapping

from app.errors import PaymentError
from app.models import Order, Payment
from app.payments.base import Charge, WebhookEvent
from app.util import format_idr


def crc16_ccitt(data: str) -> str:
    crc = 0xFFFF
    for byte in data.encode("ascii"):
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return f"{crc:04X}"


def parse_tlv(payload: str) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    i = 0
    while i < len(payload):
        if i + 4 > len(payload):
            raise ValueError("TLV terpotong")
        tag, length = payload[i : i + 2], payload[i + 2 : i + 4]
        if not (tag.isdigit() and length.isdigit()):
            raise ValueError("TLV tidak valid")
        end = i + 4 + int(length)
        if end > len(payload):
            raise ValueError("Panjang TLV melebihi payload")
        items.append((tag, payload[i + 4 : end]))
        i = end
    return items


def _tlv(tag: str, value: str) -> str:
    return f"{tag}{len(value):02d}{value}"


def validate_static_payload(payload: str) -> None:
    """Gagal cepat bila string QRIS tidak utuh (dipanggil saat start)."""
    payload = payload.strip()
    try:
        items = parse_tlv(payload)
    except ValueError as exc:
        raise ValueError(f"QRIS_STATIC_PAYLOAD tidak valid: {exc}") from None
    tags = dict(items)
    if tags.get("00") != "01":
        raise ValueError("QRIS_STATIC_PAYLOAD bukan payload QRIS (tag 00 harus 01)")
    if "63" not in tags or items[-1][0] != "63":
        raise ValueError("QRIS_STATIC_PAYLOAD tidak berakhir dengan CRC (tag 63)")
    if crc16_ccitt(payload[:-4]) != payload[-4:].upper():
        raise ValueError("CRC QRIS_STATIC_PAYLOAD salah; string tidak utuh atau salah salin")
    if tags.get("01") != "11":
        raise ValueError("QRIS_STATIC_PAYLOAD harus QR statis (tag 01 = 11)")
    if "54" in tags:
        raise ValueError("QRIS_STATIC_PAYLOAD sudah memuat nominal; pakai QR merchant statis tanpa nominal")


def make_dynamic(static_payload: str, amount: int) -> str:
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        raise PaymentError("Nominal QRIS harus bilangan bulat positif")
    items = [(t, v) for t, v in parse_tlv(static_payload.strip()) if t not in ("54", "63")]
    out: list[tuple[str, str]] = []
    placed = False
    for tag, value in items:
        if tag == "01":
            value = "12"
        if not placed and int(tag) > 54:
            out.append(("54", str(amount)))
            placed = True
        out.append((tag, value))
    if not placed:
        out.append(("54", str(amount)))
    body = "".join(_tlv(t, v) for t, v in out) + "6304"
    return body + crc16_ccitt(body)


class StaticQrisProvider:
    supports_webhook = False
    currencies = ("IDR",)

    def __init__(self, static_payload: str, name: str = "qris_static"):
        validate_static_payload(static_payload)
        self.name = name
        self._payload = static_payload.strip()

    async def create_charge(self, order: Order) -> Charge:
        if order.currency != "IDR":
            raise PaymentError("Provider ini hanya mendukung IDR")
        return Charge(
            provider=self.name,
            reference=order.public_id,
            amount=order.total,
            currency="IDR",
            instructions=(
                f"Scan QRIS, bayar tepat {format_idr(order.total)} sebelum pesanan kedaluwarsa. "
                "Pesanan diproses setelah admin memastikan pembayaran masuk."
            ),
            qr_payload=make_dynamic(self._payload, order.total),
            expires_at=order.expires_at,
        )

    def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent:
        raise PaymentError("qris_static tidak punya webhook; konfirmasi dilakukan admin", code="no_webhook")

    async def refund(self, payment: Payment, *, tg_id: int | None = None) -> None:
        raise PaymentError("Refund dilakukan manual lewat aplikasi merchant", code="manual_refund")
