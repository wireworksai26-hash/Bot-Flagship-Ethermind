from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ConflictError, NotFoundError, ValidationFailed
from app.models import OrderLine, Product, StockItem
from app.states import ProductKind, StockStatus
from app.util import clean_text, is_strict_int

SKU_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,39}$")
MAX_PRICE = 1_000_000_000
MAX_STOCK_BATCH = 1000
MAX_SECRET_LEN = 500


def _check_price(name: str, value: int | None, max_value: int) -> int | None:
    if value is None:
        return None
    if not is_strict_int(value) or value <= 0 or value > max_value:
        raise ValidationFailed(f"{name} harus bilangan bulat positif", details={"field": name})
    return value


async def upsert_product(
    s: AsyncSession,
    *,
    sku: str,
    name: str,
    description: str = "",
    price_idr: int | None = None,
    price_stars: int | None = None,
    kind: str = "link",
    payload: str | None = None,
    max_per_order: int = 5,
    is_active: bool = True,
    sort_order: int = 0,
) -> Product:
    if not isinstance(sku, str) or not SKU_RE.match(sku):
        raise ValidationFailed("SKU tidak valid (2-40 karakter huruf, angka, _ atau -)", details={"field": "sku"})
    name = clean_text(name or "")
    if not 2 <= len(name) <= 120:
        raise ValidationFailed("Nama produk 2-120 karakter", details={"field": "name"})
    try:
        ProductKind(kind)
    except ValueError:
        raise ValidationFailed("Jenis produk tidak dikenal", details={"field": "kind"}) from None
    price_idr = _check_price("price_idr", price_idr, MAX_PRICE)
    price_stars = _check_price("price_stars", price_stars, 100_000)
    if price_idr is None and price_stars is None:
        raise ValidationFailed("Isi minimal satu harga (IDR atau Stars)")
    if not is_strict_int(max_per_order) or not 1 <= max_per_order <= 100:
        raise ValidationFailed("max_per_order 1-100", details={"field": "max_per_order"})
    if kind in (ProductKind.LINK, ProductKind.FILE) and not (payload and payload.strip()):
        raise ValidationFailed("Produk link/file wajib punya payload", details={"field": "payload"})
    product = await s.scalar(select(Product).where(Product.sku == sku))
    if product is None:
        product = Product(sku=sku, name=name)
        s.add(product)
    product.name = name
    product.description = clean_text(description or "", multiline=True)[:2000]
    product.price_idr = price_idr
    product.price_stars = price_stars
    product.kind = kind
    product.payload = payload.strip() if payload else None
    product.max_per_order = max_per_order
    product.is_active = bool(is_active)
    product.sort_order = sort_order
    await s.flush()
    return product


async def get_product_by_sku(s: AsyncSession, sku: str) -> Product:
    product = await s.scalar(select(Product).where(Product.sku == sku))
    if product is None:
        raise NotFoundError("Produk tidak ditemukan")
    return product


async def list_products(s: AsyncSession, *, active_only: bool = True) -> list[Product]:
    stmt = select(Product).order_by(Product.sort_order, Product.id)
    if active_only:
        stmt = stmt.where(Product.is_active.is_(True))
    return list((await s.scalars(stmt)).all())


async def available_stock(s: AsyncSession, product_id: int) -> int:
    return int(
        await s.scalar(
            select(func.count(StockItem.id)).where(
                StockItem.product_id == product_id, StockItem.status == StockStatus.AVAILABLE
            )
        )
        or 0
    )


@dataclass
class StockAddResult:
    added: int
    duplicates: int
    rejected: int


async def add_stock(s: AsyncSession, sku: str, secrets: list[str]) -> StockAddResult:
    product = await get_product_by_sku(s, sku)
    if product.kind != ProductKind.KEY:
        raise ValidationFailed("Stok hanya untuk produk berjenis key")
    if not isinstance(secrets, list) or not secrets:
        raise ValidationFailed("Daftar stok kosong")
    if len(secrets) > MAX_STOCK_BATCH:
        raise ValidationFailed(f"Maksimal {MAX_STOCK_BATCH} item per permintaan")
    existing = set(
        (await s.scalars(select(StockItem.secret).where(StockItem.product_id == product.id))).all()
    )
    added = duplicates = rejected = 0
    seen: set[str] = set()
    for raw in secrets:
        if not isinstance(raw, str):
            rejected += 1
            continue
        value = clean_text(raw)
        if not value or len(value) > MAX_SECRET_LEN:
            rejected += 1
            continue
        if value in existing or value in seen:
            duplicates += 1
            continue
        seen.add(value)
        s.add(StockItem(product_id=product.id, secret=value, status=StockStatus.AVAILABLE))
        added += 1
    await s.flush()
    return StockAddResult(added=added, duplicates=duplicates, rejected=rejected)


async def delete_product(s: AsyncSession, sku: str) -> str:
    """Hapus produk beserta stoknya. Ditolak bila sudah pernah dipesan (riwayat pesanan harus utuh): nonaktifkan saja."""
    product = await get_product_by_sku(s, sku)
    used = await s.scalar(select(func.count(OrderLine.id)).where(OrderLine.product_id == product.id))
    if used:
        raise ConflictError(
            f"Produk sudah punya {used} baris pesanan sehingga tidak bisa dihapus. Nonaktifkan agar tidak tampil di katalog.",
            code="product_in_use",
        )
    await s.execute(delete(StockItem).where(StockItem.product_id == product.id))
    await s.delete(product)
    return product.name


def _mask(secret: str) -> str:
    return secret if len(secret) <= 8 else f"{secret[:4]}...{secret[-3:]}"


async def list_stock_items(s: AsyncSession, sku: str, *, status: str | None = None, limit: int = 200) -> list[dict]:
    product = await get_product_by_sku(s, sku)
    q = select(StockItem).where(StockItem.product_id == product.id).order_by(StockItem.id.desc()).limit(limit)
    if status:
        q = q.where(StockItem.status == status)
    rows = (await s.scalars(q)).all()
    return [{"id": r.id, "status": r.status, "preview": _mask(r.secret), "order_id": r.order_id} for r in rows]


async def delete_stock_item(s: AsyncSession, sku: str, item_id: int) -> None:
    product = await get_product_by_sku(s, sku)
    item = await s.get(StockItem, item_id)
    if item is None or item.product_id != product.id:
        raise NotFoundError("Item stok tidak ditemukan")
    if item.status != StockStatus.AVAILABLE:
        raise ConflictError("Hanya stok berstatus tersedia yang bisa dihapus", code="stock_not_available")
    await s.delete(item)
