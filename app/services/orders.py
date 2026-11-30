from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.config import Settings
from app.errors import ConflictError, Forbidden, InvalidTransition, NotFoundError, OutOfStock, ValidationFailed
from app.models import Order, OrderLine, Product, StockItem, User
from app.services.audit import audit
from app.states import CURRENCIES, OrderStatus, ProductKind, StockStatus, ensure_transition
from app.util import is_strict_int, new_public_id

MAX_TOTAL = 100_000_000_000
BATCH = 200


@dataclass(frozen=True)
class ItemRequest:
    product_id: int
    qty: int


async def reserve_stock(
    s: AsyncSession, product_id: int, qty: int, order_id: int, until: datetime | None
) -> None:
    ids = (
        await s.scalars(
            select(StockItem.id)
            .where(StockItem.product_id == product_id, StockItem.status == StockStatus.AVAILABLE)
            .order_by(StockItem.id)
            .limit(qty)
            .with_for_update(skip_locked=True)
        )
    ).all()
    if len(ids) < qty:
        raise OutOfStock("Stok produk tidak cukup", details={"product_id": product_id})
    result = await s.execute(
        update(StockItem)
        .where(StockItem.id.in_(ids), StockItem.status == StockStatus.AVAILABLE)
        .values(status=StockStatus.RESERVED, order_id=order_id, reserved_until=until)
    )
    if result.rowcount != qty:
        raise OutOfStock("Stok produk tidak cukup", details={"product_id": product_id})


async def release_stock(s: AsyncSession, order_id: int) -> int:
    result = await s.execute(
        update(StockItem)
        .where(StockItem.order_id == order_id, StockItem.status == StockStatus.RESERVED)
        .values(status=StockStatus.AVAILABLE, order_id=None, reserved_until=None)
    )
    return result.rowcount or 0


def _normalize_items(items: list[ItemRequest], max_lines: int) -> dict[int, int]:
    if not isinstance(items, list) or not items:
        raise ValidationFailed("Keranjang kosong")
    merged: dict[int, int] = {}
    for it in items:
        if not is_strict_int(it.product_id) or not is_strict_int(it.qty):
            raise ValidationFailed("Item keranjang tidak valid")
        if it.qty < 1:
            raise ValidationFailed("Jumlah minimal 1")
        merged[it.product_id] = merged.get(it.product_id, 0) + it.qty
    if len(merged) > max_lines:
        raise ValidationFailed(f"Maksimal {max_lines} jenis produk per pesanan")
    return merged


async def create_order(
    s: AsyncSession,
    settings: Settings,
    user: User,
    items: list[ItemRequest],
    currency: str,
    *,
    now: datetime | None = None,
) -> Order:
    now = now or utcnow()
    if currency not in CURRENCIES:
        raise ValidationFailed("Mata uang tidak didukung", details={"field": "currency"})
    if user.is_banned:
        raise Forbidden("Akun Anda tidak dapat membuat pesanan")
    merged = _normalize_items(items, settings.max_order_lines)

    pending = await s.scalars(
        select(Order.id).where(Order.user_id == user.id, Order.status == OrderStatus.PENDING, Order.expires_at > now)
    )
    if len(pending.all()) >= settings.max_pending_orders:
        raise ConflictError(
            "Terlalu banyak pesanan yang belum dibayar. Selesaikan atau batalkan dulu.", code="too_many_pending"
        )

    products = {
        p.id: p
        for p in (await s.scalars(select(Product).where(Product.id.in_(list(merged.keys()))))).all()
    }
    lines: list[tuple[Product, int, int]] = []
    total = 0
    for pid, qty in merged.items():
        product = products.get(pid)
        if product is None or not product.is_active:
            raise NotFoundError("Produk tidak tersedia", details={"product_id": pid})
        if qty > product.max_per_order:
            raise ValidationFailed(
                f"Maksimal {product.max_per_order} untuk {product.name}", details={"product_id": pid}
            )
        unit = product.price_idr if currency == "IDR" else product.price_stars
        if unit is None:
            raise ValidationFailed(f"{product.name} tidak tersedia dalam {currency}", details={"product_id": pid})
        total += unit * qty
        lines.append((product, qty, unit))
    if total <= 0 or total > MAX_TOTAL:
        raise ValidationFailed("Total pesanan tidak valid")

    expires_at = now + timedelta(minutes=settings.order_ttl_minutes)
    order = None
    for _ in range(5):
        try:
            async with s.begin_nested():
                order = Order(
                    public_id=new_public_id("ETH"),
                    user_id=user.id,
                    status=OrderStatus.PENDING,
                    currency=currency,
                    total=total,
                    expires_at=expires_at,
                    created_at=now,
                )
                order.user = user
                s.add(order)
                await s.flush()
            break
        except IntegrityError:
            order = None
    if order is None:
        raise ConflictError("Gagal membuat kode pesanan, coba lagi")

    for product, qty, unit in lines:
        s.add(
            OrderLine(
                order_id=order.id,
                product_id=product.id,
                sku=product.sku,
                name=product.name,
                kind=product.kind,
                qty=qty,
                unit_price=unit,
                line_total=unit * qty,
            )
        )
        if product.kind == ProductKind.KEY:
            await reserve_stock(s, product.id, qty, order.id, expires_at)
    await s.flush()
    await s.refresh(order, attribute_names=["lines"])
    await audit(s, f"user:{user.tg_id}", "order.create", "order", order.public_id, {"total": total, "currency": currency})
    return order


async def find_recent_duplicate(
    s: AsyncSession, user: User, wanted: dict[int, int], currency: str, *, now: datetime | None = None, window_seconds: int = 60
) -> Order | None:
    """Pesanan pending identik yang baru dibuat (mis. dobel-tap) dipakai ulang, bukan dibuat dua kali."""
    now = now or utcnow()
    rows = await s.scalars(
        select(Order).where(
            Order.user_id == user.id,
            Order.status == OrderStatus.PENDING,
            Order.currency == currency,
            Order.expires_at > now,
            Order.created_at > now - timedelta(seconds=window_seconds),
        )
    )
    for order in rows.all():
        if {ln.product_id: ln.qty for ln in order.lines} == wanted:
            return order
    return None


async def get_order(
    s: AsyncSession, public_id: str, *, user: User | None = None, lock: bool = False
) -> Order:
    stmt = select(Order).where(Order.public_id == public_id)
    if lock:
        stmt = stmt.with_for_update(of=Order)
    order = await s.scalar(stmt)
    if order is None or (user is not None and order.user_id != user.id):
        raise NotFoundError("Pesanan tidak ditemukan")
    return order


async def list_user_orders(s: AsyncSession, user: User, limit: int = 10) -> list[Order]:
    stmt = select(Order).where(Order.user_id == user.id).order_by(Order.id.desc()).limit(max(1, min(limit, 50)))
    return list((await s.scalars(stmt)).all())


async def cancel_order(s: AsyncSession, public_id: str, user: User) -> Order:
    order = await get_order(s, public_id, user=user, lock=True)
    ensure_transition(order.status, OrderStatus.CANCELLED)
    order.status = OrderStatus.CANCELLED
    await release_stock(s, order.id)
    await audit(s, f"user:{user.tg_id}", "order.cancel", "order", order.public_id)
    return order


async def expire_orders(s: AsyncSession, *, now: datetime | None = None, batch: int = BATCH) -> int:
    now = now or utcnow()
    ids = (
        await s.scalars(
            select(Order.id)
            .where(Order.status == OrderStatus.PENDING, Order.expires_at <= now)
            .order_by(Order.id)
            .limit(batch)
        )
    ).all()
    count = 0
    for oid in ids:
        order = await s.scalar(select(Order).where(Order.id == oid).with_for_update(of=Order))
        if order is None or order.status != OrderStatus.PENDING or order.expires_at > now:
            continue
        order.status = OrderStatus.EXPIRED
        await release_stock(s, order.id)
        count += 1
    if count:
        await audit(s, "system", "order.expire", "order", "batch", {"count": count})
    return count


async def admin_cancel_order(s: AsyncSession, public_id: str, actor: str) -> Order:
    """Admin membatalkan pesanan yang masih menunggu pembayaran dan melepas stoknya."""
    order = await get_order(s, public_id, lock=True)
    if order.status != OrderStatus.PENDING:
        raise InvalidTransition("Hanya pesanan yang menunggu pembayaran yang bisa dibatalkan admin")
    order.status = ensure_transition(order.status, OrderStatus.CANCELLED)
    await release_stock(s, order.id)
    await audit(s, actor, "order.admin_cancel", "order", order.public_id)
    return order
