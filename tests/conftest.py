from __future__ import annotations

import os
import tempfile

import pytest
import pytest_asyncio

from app.config import Settings
from app.db import Database
from app.errors import DeliveryBlocked, DeliveryTransient
from app.services.catalog import add_stock, upsert_product
from app.services.users import upsert_user

BOT_TOKEN = "123456:TEST-token-for-unit-tests"
PG_URL: str | None = None


@pytest.fixture(scope="session", autouse=True)
def _postgres_server():
    """TEST_DB=postgres menjalankan seluruh suite pada Postgres sungguhan (server tertanam)."""
    global PG_URL
    if os.environ.get("TEST_DB") != "postgres":
        yield
        return
    import pixeltable_pgserver as pgserver

    srv = pgserver.get_server(tempfile.mkdtemp(prefix="pgtest_"))
    PG_URL = srv.get_uri().replace("postgresql://", "postgresql+asyncpg://").replace(":@", "@")
    try:
        yield
    finally:
        PG_URL = None
        srv.cleanup()


def make_settings(tmp_path=None, **kw) -> Settings:
    base = dict(
        app_env="dev",
        bot_token=BOT_TOKEN,
        telegram_webhook_secret="hook-secret-for-tests",
        admin_api_token="admin-token-for-tests-abcdefghijkl",
        payment_hmac_secret="payment-secret-for-tests-abcdefghij",
        payment_providers="mock,stars",
        admin_ids="999",
        database_url=PG_URL or (f"sqlite+aiosqlite:///{tmp_path}/test.db" if tmp_path else "sqlite+aiosqlite:///:memory:"),
        tier="flagship",
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


class FakeNotifier:
    def __init__(self):
        self.messages: list[tuple[int, str]] = []
        self.documents: list[tuple[int, str, str]] = []
        self.alerts: list[str] = []
        self.fail_next: list[Exception] = []

    async def send_message(self, tg_id: int, text: str) -> None:
        if self.fail_next:
            raise self.fail_next.pop(0)
        self.messages.append((tg_id, text))

    async def send_document(self, tg_id: int, file_id: str, caption: str) -> None:
        self.documents.append((tg_id, file_id, caption))

    async def alert_admins(self, text: str) -> None:
        self.alerts.append(text)


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest_asyncio.fixture
async def db(settings):
    database = Database(settings.database_url)
    await database.drop_all()
    await database.create_all()
    yield database
    await database.drop_all()
    await database.dispose()


@pytest.fixture
def notifier():
    return FakeNotifier()


@pytest_asyncio.fixture
async def seeded(db):
    """Produk demo: key terbatas (3), link, file, manual; plus dua pengguna."""
    async with db.begin() as s:
        key = await upsert_product(
            s, sku="KEY-1", name="Lisensi Pro", price_idr=150_000, price_stars=100, kind="key", max_per_order=5
        )
        link = await upsert_product(
            s, sku="EBOOK", name="E-book Jualan", price_idr=50_000, price_stars=40, kind="link", payload="https://example.com/ebook"
        )
        file = await upsert_product(
            s, sku="TPL", name="Template", price_idr=75_000, kind="file", payload="FILE_ID_123"
        )
        manual = await upsert_product(s, sku="JASA", name="Setup Bot", price_idr=500_000, kind="manual")
        await add_stock(s, "KEY-1", ["KEY-AAA", "KEY-BBB", "KEY-CCC"])
        u1 = await upsert_user(s, 1001, "budi", "Budi")
        u2 = await upsert_user(s, 1002, "sari", "Sari")
    return dict(key=key.id, link=link.id, file=file.id, manual=manual.id, u1=u1.id, u2=u2.id, tg1=1001, tg2=1002)


__all__ = ["make_settings", "FakeNotifier", "DeliveryBlocked", "DeliveryTransient"]
