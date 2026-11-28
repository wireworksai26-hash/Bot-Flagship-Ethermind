import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.clock import utcnow
from app.errors import ConflictError, Forbidden, NotFoundError, OutOfStock, ValidationFailed
from app.models import Order, Product, StockItem, User
from app.services import orders as osvc
from app.services.catalog import add_stock, available_stock, upsert_product
from app.services.orders import ItemRequest
from app.states import OrderStatus, StockStatus


async def _user(s, uid):
    return await s.get(User, uid)


async def _make(db, settings, uid, items, currency="IDR"):
    async with db.begin() as s:
        user = await _user(s, uid)
        return await osvc.create_order(s, settings, user, items, currency)


async def test_create_order_snapshots_price_and_totals(db, settings, seeded):
    order = await _make(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 2), ItemRequest(seeded["file"], 1)])
    assert order.total == 2 * 50_000 + 75_000
    assert order.status == OrderStatus.PENDING
    async with db.begin() as s:
        p = await s.get(Product, seeded["link"])
        p.price_idr = 999_999
    async with db.session() as s:
        again = await osvc.get_order(s, order.public_id)
        assert again.total == 175_000
        assert {ln.unit_price for ln in again.lines} == {50_000, 75_000}


async def test_duplicate_items_merge(db, settings, seeded):
    order = await _make(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1), ItemRequest(seeded["link"], 2)])
    assert len(order.lines) == 1 and order.lines[0].qty == 3


@pytest.mark.parametrize("qty", [0, -1])
async def test_non_positive_qty_rejected(db, settings, seeded, qty):
    with pytest.raises(ValidationFailed):
        await _make(db, settings, seeded["u1"], [ItemRequest(seeded["link"], qty)])


@pytest.mark.parametrize("bad", [True, 1.5, "2"])
async def test_non_int_qty_rejected(db, settings, seeded, bad):
    with pytest.raises(ValidationFailed):
        await _make(db, settings, seeded["u1"], [ItemRequest(seeded["link"], bad)])


async def test_empty_cart_rejected(db, settings, seeded):
    with pytest.raises(ValidationFailed):
        await _make(db, settings, seeded["u1"], [])


async def test_qty_over_max_per_order_rejected(db, settings, seeded):
    with pytest.raises(ValidationFailed):
        await _make(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 6)])


async def test_too_many_lines_rejected(db, settings, seeded):
    s2 = settings.model_copy(update={"max_order_lines": 1})
    with pytest.raises(ValidationFailed):
        await _make(db, s2, seeded["u1"], [ItemRequest(seeded["link"], 1), ItemRequest(seeded["file"], 1)])


async def test_unknown_and_inactive_product_rejected(db, settings, seeded):
    with pytest.raises(NotFoundError):
        await _make(db, settings, seeded["u1"], [ItemRequest(99999, 1)])
    async with db.begin() as s:
        (await s.get(Product, seeded["link"])).is_active = False
    with pytest.raises(NotFoundError):
        await _make(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])


async def test_currency_without_price_rejected(db, settings, seeded):
    with pytest.raises(ValidationFailed):
        await _make(db, settings, seeded["u1"], [ItemRequest(seeded["file"], 1)], currency="XTR")
    with pytest.raises(ValidationFailed):
        await _make(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)], currency="USD")


async def test_banned_user_cannot_order(db, settings, seeded):
    async with db.begin() as s:
        (await s.get(User, seeded["u1"])).is_banned = True
    with pytest.raises(Forbidden):
        await _make(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])


async def test_pending_order_limit(db, settings, seeded):
    for _ in range(settings.max_pending_orders):
        await _make(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    with pytest.raises(ConflictError) as exc:
        await _make(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    assert exc.value.code == "too_many_pending"
    await _make(db, settings, seeded["u2"], [ItemRequest(seeded["link"], 1)])


async def test_key_stock_reserved_and_out_of_stock_rolls_back(db, settings, seeded):
    order = await _make(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 2)])
    async with db.session() as s:
        assert await available_stock(s, seeded["key"]) == 1
        reserved = (await s.scalars(select(StockItem).where(StockItem.order_id == order.id))).all()
        assert len(reserved) == 2 and all(r.status == StockStatus.RESERVED for r in reserved)
    before = None
    async with db.session() as s:
        before = (await s.scalar(select(func.count(Order.id))))
    with pytest.raises(OutOfStock):
        await _make(db, settings, seeded["u2"], [ItemRequest(seeded["link"], 1), ItemRequest(seeded["key"], 2)])
    async with db.session() as s:
        assert await s.scalar(select(func.count(Order.id))) == before
        assert await available_stock(s, seeded["key"]) == 1


async def test_last_stock_item_under_concurrency_only_one_wins(db, settings, seeded):
    async with db.begin() as s:
        for item in (await s.scalars(select(StockItem))).all():
            await s.delete(item)
        await add_stock(s, "KEY-1", ["ONLY-ONE"])
        users = []
        for i in range(8):
            from app.services.users import upsert_user

            users.append((await upsert_user(s, 5000 + i, f"u{i}", f"U{i}")).id)

    async def attempt(uid):
        try:
            await _make(db, settings, uid, [ItemRequest(seeded["key"], 1)])
            return "ok"
        except OutOfStock:
            return "oos"

    results = await asyncio.gather(*(attempt(u) for u in users))
    assert results.count("ok") == 1
    assert results.count("oos") == 7
    async with db.session() as s:
        assert await available_stock(s, seeded["key"]) == 0


async def test_expire_releases_stock_and_is_idempotent(db, settings, seeded):
    order = await _make(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 3)])
    future = utcnow() + timedelta(minutes=settings.order_ttl_minutes + 1)
    async with db.begin() as s:
        assert await osvc.expire_orders(s, now=future) == 1
    async with db.begin() as s:
        assert await osvc.expire_orders(s, now=future) == 0
    async with db.session() as s:
        assert (await osvc.get_order(s, order.public_id)).status == OrderStatus.EXPIRED
        assert await available_stock(s, seeded["key"]) == 3


async def test_not_yet_expired_orders_untouched(db, settings, seeded):
    await _make(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    async with db.begin() as s:
        assert await osvc.expire_orders(s, now=utcnow()) == 0


async def test_cancel_only_owner_and_only_pending(db, settings, seeded):
    order = await _make(db, settings, seeded["u1"], [ItemRequest(seeded["key"], 1)])
    async with db.begin() as s:
        other = await _user(s, seeded["u2"])
        with pytest.raises(NotFoundError):
            await osvc.cancel_order(s, order.public_id, other)
    async with db.begin() as s:
        mine = await _user(s, seeded["u1"])
        cancelled = await osvc.cancel_order(s, order.public_id, mine)
        assert cancelled.status == OrderStatus.CANCELLED
    async with db.session() as s:
        assert await available_stock(s, seeded["key"]) == 3
    async with db.begin() as s:
        mine = await _user(s, seeded["u1"])
        from app.errors import InvalidTransition

        with pytest.raises(InvalidTransition):
            await osvc.cancel_order(s, order.public_id, mine)


async def test_get_order_hides_other_users_orders(db, settings, seeded):
    order = await _make(db, settings, seeded["u1"], [ItemRequest(seeded["link"], 1)])
    async with db.session() as s:
        other = await _user(s, seeded["u2"])
        with pytest.raises(NotFoundError):
            await osvc.get_order(s, order.public_id, user=other)


async def test_catalog_validation(db):
    async with db.begin() as s:
        with pytest.raises(ValidationFailed):
            await upsert_product(s, sku="bad sku!", name="X", price_idr=1000, kind="link", payload="u")
        with pytest.raises(ValidationFailed):
            await upsert_product(s, sku="OK1", name="Produk", price_idr=-5, kind="link", payload="u")
        with pytest.raises(ValidationFailed):
            await upsert_product(s, sku="OK2", name="Produk", price_idr=1000, kind="link")
        with pytest.raises(ValidationFailed):
            await upsert_product(s, sku="OK3", name="Produk", kind="link", payload="u")
        with pytest.raises(ValidationFailed):
            await upsert_product(s, sku="OK4", name="Produk", price_idr=True, kind="link", payload="u")


async def test_add_stock_dedupes_and_rejects(db, seeded):
    async with db.begin() as s:
        r = await add_stock(s, "KEY-1", ["KEY-AAA", "NEW-1", "NEW-1", "", "x" * 600, 5, "  NEW-2  "])
    assert (r.added, r.duplicates, r.rejected) == (2, 2, 3)
    async with db.begin() as s:
        with pytest.raises(ValidationFailed):
            await add_stock(s, "EBOOK", ["a"])
