"""Alat data produk untuk asisten AI: satu sumber fakta (nama, harga, deskripsi, stok terkini).

Dipakai oleh jawaban kutipan, daftar katalog, dan konteks yang dikirim ke model. Hanya membaca database; tidak mengubah apa pun.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Product, StockItem
from app.states import ProductKind, StockStatus

MAX_PRODUCTS = 200

PRODUCT_INTENT = re.compile(
    r"\b(harga|stok|stock|tersedia|ready|habis|beli|produk|paket|lisensi|konsultasi|audit|template|ebook|e-book|kit)\b",
    re.IGNORECASE,
)


@dataclass
class ProductFact:
    id: int
    sku: str
    name: str
    kind: str
    price_idr: int | None
    price_stars: int | None
    description: str
    stock: int | None  # hanya produk kunci; None = tidak dibatasi

    @property
    def price_text(self) -> str:
        prices = []
        if self.price_idr:
            prices.append(f"Rp{self.price_idr:,}".replace(",", "."))
        if self.price_stars:
            prices.append(f"{self.price_stars} Stars")
        return " atau ".join(prices) if prices else "hubungi admin"

    @property
    def stock_text(self) -> str | None:
        if self.stock is None:
            return None
        return f"stok {self.stock}" if self.stock > 0 else "stok habis"

    @property
    def intro(self) -> str:
        return (self.description or "").strip().split("\n\n")[0]

    def one_line(self) -> str:  # noqa: D102
        extra = f", {self.stock_text}" if self.stock_text else ""
        return f"{self.name} ({self.price_text}{extra})"

    def snippet(self) -> str:
        stock = f" Stok: {'tersedia ' + str(self.stock) + ' unit' if self.stock else 'habis'}." if self.stock is not None else ""
        return f"{self.name}. Harga: {self.price_text}.{stock} {self.intro}".strip()[:700]


def is_product_question(question: str) -> bool:
    return bool(PRODUCT_INTENT.search(question))


async def list_products(s: AsyncSession, limit: int = MAX_PRODUCTS) -> list[ProductFact]:
    """Produk aktif berurutan tampil, lengkap dengan stok tersedia untuk produk kunci."""
    products = (
        await s.scalars(select(Product).where(Product.is_active.is_(True)).order_by(Product.sort_order, Product.id).limit(limit))
    ).all()
    if not products:
        return []
    key_ids = [p.id for p in products if p.kind == ProductKind.KEY]
    stock: dict[int, int] = {}
    if key_ids:
        rows = await s.execute(
            select(StockItem.product_id, func.count(StockItem.id))
            .where(StockItem.product_id.in_(key_ids), StockItem.status == StockStatus.AVAILABLE)
            .group_by(StockItem.product_id)
        )
        stock = {pid: int(n) for pid, n in rows.all()}
    return [
        ProductFact(
            id=p.id, sku=p.sku, name=p.name, kind=p.kind, price_idr=p.price_idr, price_stars=p.price_stars,
            description=p.description or "", stock=(stock.get(p.id, 0) if p.kind == ProductKind.KEY else None),
        )
        for p in products
    ]


def facts_block(facts: list[ProductFact], limit: int = 15) -> str | None:
    """Ringkasan produk untuk konteks model: nama, harga, stok, dan satu kalimat deskripsi."""
    if not facts:
        return None
    lines = ["DATA PRODUK TERKINI (harga dan stok hanya boleh diambil dari sini):"]
    for f in facts[:limit]:
        intro = f.intro[:160]
        lines.append(f"- {f.one_line()}" + (f": {intro}" if intro else ""))
    return "\n".join(lines)
