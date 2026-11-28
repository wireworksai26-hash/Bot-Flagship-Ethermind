from __future__ import annotations

import asyncio
import weakref

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.context import AppContext
from app.errors import ValidationFailed
from app.models import ChargeRecord, Order
from app.payments.base import Charge
from app.payments.registry import default_provider_for

_locks: "weakref.WeakValueDictionary[int, asyncio.Lock]" = weakref.WeakValueDictionary()


def _to_charge(rec: ChargeRecord) -> Charge:
    return Charge(
        provider=rec.provider,
        reference=rec.reference,
        amount=rec.amount,
        currency=rec.currency,
        instructions=rec.instructions,
        qr_payload=rec.qr_payload,
        expires_at=rec.expires_at,
    )


async def _load(ctx: AppContext, order_id: int) -> Charge | None:
    async with ctx.db.session() as s:
        rec = await s.scalar(select(ChargeRecord).where(ChargeRecord.order_id == order_id))
        return _to_charge(rec) if rec else None


async def get_or_create_charge(ctx: AppContext, order: Order) -> Charge:
    """Satu tagihan per pesanan. Panggilan ke gateway terjadi di luar transaksi database dan paling banyak sekali."""
    lock = _locks.get(order.id)
    if lock is None:
        lock = _locks.setdefault(order.id, asyncio.Lock())
    async with lock:
        existing = await _load(ctx, order.id)
        if existing is not None:
            return existing
        provider = default_provider_for(ctx.providers, order.currency)
        if provider is None:
            raise ValidationFailed(f"Metode pembayaran untuk {order.currency} belum tersedia")
        charge = await provider.create_charge(order)
        try:
            async with ctx.db.begin() as s:
                s.add(
                    ChargeRecord(
                        order_id=order.id,
                        provider=charge.provider,
                        reference=charge.reference,
                        amount=charge.amount,
                        currency=charge.currency,
                        instructions=charge.instructions,
                        qr_payload=charge.qr_payload,
                        expires_at=charge.expires_at,
                    )
                )
        except IntegrityError:
            existing = await _load(ctx, order.id)
            if existing is not None:
                return existing
            raise
        return charge
