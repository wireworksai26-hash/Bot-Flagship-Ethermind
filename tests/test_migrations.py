import asyncio

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from app.db import Base, Database
from app.migrate import alembic_config, upgrade_async
from tests.conftest import make_settings


@pytest.fixture
def mig_url(tmp_path):
    return make_settings(tmp_path).database_url


async def _reset(url):
    db = Database(url)
    async with db.engine.begin() as conn:
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    await db.drop_all()
    await db.dispose()


async def test_upgrade_head_creates_exact_model_schema(mig_url):
    await _reset(mig_url)
    await upgrade_async(mig_url)
    db = Database(mig_url)
    try:
        async with db.engine.connect() as conn:
            tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
            assert set(Base.metadata.tables) | {"alembic_version"} == tables

            def diff(sync_conn):
                ctx = MigrationContext.configure(sync_conn, opts={"compare_type": False})
                return compare_metadata(ctx, Base.metadata)

            assert await conn.run_sync(diff) == []
    finally:
        await _reset(mig_url)
        await db.dispose()


async def test_upgrade_is_idempotent_and_downgrade_removes_everything(mig_url):
    await _reset(mig_url)
    await upgrade_async(mig_url)
    await upgrade_async(mig_url)
    await asyncio.to_thread(command.downgrade, alembic_config(mig_url), "base")
    db = Database(mig_url)
    try:
        async with db.engine.connect() as conn:
            tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        assert tables <= {"alembic_version"}
    finally:
        await _reset(mig_url)
        await db.dispose()


async def test_migrated_schema_works_for_the_app(mig_url, tmp_path):
    """Skema hasil migrasi harus bisa dipakai alur beli sampai kirim."""
    from app.services.catalog import add_stock, upsert_product
    from app.services.orders import ItemRequest, create_order
    from app.services.payments import confirm_payment
    from app.services.users import upsert_user

    await _reset(mig_url)
    await upgrade_async(mig_url)
    db = Database(mig_url)
    settings = make_settings(tmp_path)
    try:
        async with db.begin() as s:
            p = await upsert_product(s, sku="K1", name="Kunci", price_idr=1000, kind="key")
            await add_stock(s, "K1", ["A"])
            u = await upsert_user(s, 1, "u", "U")
            o = await create_order(s, settings, u, [ItemRequest(p.id, 1)], "IDR")
            r = await confirm_payment(s, provider="qris", event_id="e", order_public_id=o.public_id, amount=1000, currency="IDR")
            assert r.deliver
    finally:
        await _reset(mig_url)
        await db.dispose()


def test_single_migration_head():
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(alembic_config())
    assert len(script.get_heads()) == 1


async def test_refuses_database_created_without_migration_history(mig_url):
    from app.migrate import LegacyDatabaseError

    await _reset(mig_url)
    db = Database(mig_url)
    await db.create_all()
    try:
        with pytest.raises(LegacyDatabaseError):
            await upgrade_async(mig_url)
    finally:
        await _reset(mig_url)
        await db.dispose()
