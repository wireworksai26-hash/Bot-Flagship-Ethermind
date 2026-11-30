from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select

from app.clock import utcnow
from app.context import AppContext
from app.errors import NotFoundError, ValidationFailed
from app.models import Order, Product
from app.payments.base import Charge
from app.payments.registry import default_provider_for
from app.security import WebAppUser
from app.services import orders as osvc
from app.services.charges import get_or_create_charge
from app.services.orders import ItemRequest
from app.services.users import upsert_user

log = logging.getLogger("checkout")


@dataclass
class CheckoutResult:
    order: Order
    charge: Charge
    reused: bool = False


async def start_checkout(
    ctx: AppContext, identity: WebAppUser, items: list[tuple[str, int]], currency: str
) -> CheckoutResult:
    if not ctx.features.shop:
        raise NotFoundError("Toko tidak aktif")
    if default_provider_for(ctx.providers, currency) is None:
        raise ValidationFailed(f"Metode pembayaran untuk {currency} belum tersedia", details={"field": "currency"})
    skus = [sku for sku, _ in items]
    async with ctx.db.begin() as s:
        user = await upsert_user(s, identity.tg_id, identity.username, identity.first_name)
        products = {p.sku: p.id for p in (await s.scalars(select(Product).where(Product.sku.in_(skus)))).all()}
        missing = [sku for sku in skus if sku not in products]
        if missing:
            raise NotFoundError("Produk tidak tersedia", details={"sku": missing})
        wanted: dict[int, int] = {}
        for sku, qty in items:
            if isinstance(qty, int) and not isinstance(qty, bool) and qty > 0:
                wanted[products[sku]] = wanted.get(products[sku], 0) + qty
        existing = await osvc.find_recent_duplicate(s, user, wanted, currency, now=utcnow()) if wanted else None
        order = existing or await osvc.create_order(
            s, ctx.settings, user, [ItemRequest(products[sku], qty) for sku, qty in items], currency
        )
    try:
        charge = await get_or_create_charge(ctx, order)
    except Exception:
        log.exception("Pembuatan tagihan gagal; membatalkan pesanan %s", order.public_id)
        async with ctx.db.begin() as s:
            user = await upsert_user(s, identity.tg_id, identity.username, identity.first_name)
            await osvc.cancel_order(s, order.public_id, user)
        raise
    if charge.provider == "qris_static" and existing is None:
        try:
            await ctx.notifier.alert_admins(
                f"🔔 Pesanan baru {order.public_id} menunggu pembayaran QRIS: Rp{order.total:,}".replace(",", ".")
                + f" Cek mutasi merchant, lalu /bayar {order.public_id}"
            )
        except Exception:
            log.exception("Gagal memberi tahu admin soal pesanan %s", order.public_id)
    return CheckoutResult(order=order, charge=charge, reused=existing is not None)
