from datetime import datetime, timezone

import httpx
import pytest
import pytest_asyncio
from aiogram.types import Chat, Document, Message, Update
from asgi_lifespan import LifespanManager
from sqlalchemy import select

from app.bot.factory import build_dispatcher
from app.errors import ConflictError, DeliveryBlocked, ValidationFailed
from app.main import build_context, create_app
from app.models import Order, PackageDelivery, User
from app.services import packages as pk
from app.services.catalog import upsert_product
from app.services.orders import ItemRequest, create_order
from app.services.payment_flow import process_confirmed_payment
from tests.botkit import FakeSession, SendMessage, _bind, _ids, _user, cb_update, make_bot, msg_update
from tests.conftest import make_settings

SUPER = 777
SUPER_TOKEN = "superadmin-token-for-tests-abcdefghijkl"
ADMIN = {"Authorization": "Bearer admin-token-for-tests-abcdefghijkl"}
SUPER_H = {"Authorization": f"Bearer {SUPER_TOKEN}"}


@pytest.fixture
def sset(settings):
    return make_settings(
        database_url=settings.database_url, superadmin_ids=str(SUPER), superadmin_api_token=SUPER_TOKEN,
    )


@pytest_asyncio.fixture
async def ctx(db, sset, notifier, seeded):
    return build_context(sset, db=db, notifier=notifier)


async def _add(ctx, tier, title, kind="file", ref=None):
    async with ctx.db.begin() as s:
        await pk.add_file(s, tier=tier, title=title, kind=kind, ref=ref or f"FID-{title}", actor="test")


async def test_files_are_cumulative_by_tier(ctx):
    await _add(ctx, "basic", "Panduan")
    await _add(ctx, "pro", "Modul AI")
    await _add(ctx, "flagship", "Mini app", kind="link", ref="https://example.com/m")
    async with ctx.db.session() as s:
        assert [f.title for f in await pk.files_for(s, "basic")] == ["Panduan"]
        assert [f.title for f in await pk.files_for(s, "pro")] == ["Panduan", "Modul AI"]
        assert [f.title for f in await pk.files_for(s, "flagship")] == ["Panduan", "Modul AI", "Mini app"]


async def test_add_file_validation(ctx):
    async with ctx.db.begin() as s:
        with pytest.raises(ValidationFailed):
            await pk.add_file(s, tier="gold", title="x1", kind="file", ref="a", actor="t")
        with pytest.raises(ValidationFailed):
            await pk.add_file(s, tier="basic", title="Tautan", kind="link", ref="http://insecure.example", actor="t")
        with pytest.raises(ValidationFailed):
            await pk.add_file(s, tier="basic", title="Tautan", kind="link", ref="javascript:alert(1)", actor="t")
        with pytest.raises(ValidationFailed):
            await pk.add_file(s, tier="basic", title="x", kind="file", ref="a", actor="t")


async def test_send_package_delivers_files_and_records(ctx, notifier):
    await _add(ctx, "basic", "Panduan")
    await _add(ctx, "pro", "Modul AI", kind="link", ref="https://example.com/ai")
    n = await pk.send_package(ctx, 4242, "pro", actor="tg:777")
    assert n == 2
    assert notifier.documents == [(4242, "FID-Panduan", "Panduan")]
    texts = [m for _, m in notifier.messages]
    assert "Paket Pro" in texts[0] and any("https://example.com/ai" in t for t in texts)
    async with ctx.db.session() as s:
        rec = (await s.scalars(select(PackageDelivery))).all()
    assert len(rec) == 1 and rec[0].tg_id == 4242 and rec[0].files_count == 2


async def test_send_package_without_files_or_to_blocked_client(ctx, notifier):
    with pytest.raises(ValidationFailed):
        await pk.send_package(ctx, 4242, "basic", actor="t")
    await _add(ctx, "basic", "Panduan")
    notifier.fail_next.append(DeliveryBlocked("bot was blocked"))
    with pytest.raises(ConflictError) as ei:
        await pk.send_package(ctx, 4242, "basic", actor="t")
    assert ei.value.code == "client_blocked"
    async with ctx.db.session() as s:
        assert not (await s.scalars(select(PackageDelivery))).all()


async def _paid_package_order(ctx, sku="PAKET-PRO-DP", price=1_450_000):
    async with ctx.db.begin() as s:
        p = await upsert_product(s, sku=sku, name="Paket", price_idr=price, kind="manual", max_per_order=1)
        user = (await s.scalars(select(User).where(User.tg_id == 1001))).one()
        order = await create_order(s, ctx.settings, user, [ItemRequest(p.id, 1)], "IDR")
        pid, total = order.public_id, order.total
    await process_confirmed_payment(
        ctx, provider="mock", event_id=f"ev-{pid}", order_public_id=pid, amount=total, currency="IDR"
    )
    return pid


async def test_auto_send_only_when_enabled_and_only_once(ctx, notifier):
    await _add(ctx, "basic", "Panduan")
    await _add(ctx, "pro", "Modul AI")
    pid = await _paid_package_order(ctx)
    assert notifier.documents == []  # otomatis masih mati

    async with ctx.db.begin() as s:
        await pk.set_auto(s, "pro", True, "t")
    assert await pk.auto_send_for_order(ctx, pid) == 2
    assert [d[0] for d in notifier.documents] == [1001, 1001]
    assert await pk.auto_send_for_order(ctx, pid) == 0  # tidak terkirim dua kali
    assert len(notifier.documents) == 2


async def test_auto_send_ignores_non_package_orders_and_never_raises(ctx, notifier):
    async with ctx.db.begin() as s:
        await pk.set_auto(s, "pro", True, "t")
    pid = await _paid_package_order(ctx)  # belum ada file: gagal tapi tidak melempar
    assert await pk.auto_send_for_order(ctx, pid) == 0
    assert any("gagal" in a for a in notifier.alerts)
    assert await pk.auto_send_for_order(ctx, "ETH-TIDAKADA") == 0


# ---- bot ----

@pytest_asyncio.fixture
async def rig(ctx, notifier):
    session = FakeSession()
    bot = make_bot(session)
    dp = build_dispatcher(ctx)

    class R:
        pass

    r = R()
    r.ctx, r.session, r.notifier = ctx, session, notifier

    async def say(uid, text, name="Budi"):
        await dp.feed_update(bot, msg_update(uid, text, bot, name))

    async def tap(uid, data, name="Budi"):
        await dp.feed_update(bot, cb_update(uid, data, bot, name))

    async def upload(uid, caption, file_id="BQACAgFILE", name="panduan.pdf"):
        msg = Message(
            message_id=next(_ids), date=datetime.now(timezone.utc), chat=Chat(id=uid, type="private"), from_user=_user(uid),
            document=Document(file_id=file_id, file_unique_id="u" + file_id, file_name=name), caption=caption,
        )
        await dp.feed_update(bot, _bind(Update(update_id=next(_ids), message=msg), bot))

    r.say, r.tap, r.upload = say, tap, upload
    return r


async def test_superadmin_uploads_lists_sends_and_toggles(rig, notifier):
    await rig.upload(SUPER, "basic Panduan Instalasi", file_id="FILE-1")
    await rig.upload(SUPER, "pro Modul AI", file_id="FILE-2")
    assert any("Tersimpan di paket basic" in t for t in rig.session.texts(SUPER))

    await rig.say(SUPER, "/paketfile")
    listing = rig.session.texts(SUPER)[-1]
    assert "Panduan Instalasi" in listing and "Modul AI" in listing

    await rig.say(SUPER, "/kirimpaket 4242 pro")
    assert [d[:2] for d in notifier.documents] == [(4242, "FILE-1"), (4242, "FILE-2")]

    await rig.say(SUPER, "/autopaket pro on")
    assert "pro: ON" in rig.session.texts(SUPER)[-1]


async def test_document_without_tier_is_rejected_politely(rig, db):
    await rig.upload(SUPER, "ini bukan paket")
    assert any("Tambahkan keterangan paket" in t for t in rig.session.texts(SUPER))
    async with db.session() as s:
        assert await pk.list_files(s) == []


async def test_regular_user_and_plain_admin_cannot_use_superadmin_commands(rig, db, notifier):
    await rig.upload(1001, "basic Curian")
    await rig.upload(999, "basic Admin biasa")  # 999 = ADMIN_IDS, bukan superadmin
    await rig.say(999, "/kirimpaket 4242 basic")
    await rig.say(1001, "/autopaket basic on")
    async with db.session() as s:
        assert await pk.list_files(s) == []
        assert (await pk.auto_settings(s))["basic"] is False
    assert notifier.documents == []


async def test_superadmin_also_has_admin_commands(rig):
    await rig.say(SUPER, "/stats")
    assert any("Ringkasan pesanan" in t for t in rig.session.texts(SUPER))


# ---- API ----

@pytest_asyncio.fixture
async def client(ctx):
    app = create_app(ctx.settings, ctx=ctx, run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://t") as c:
            yield c


async def test_super_api_requires_superadmin_token(client):
    assert (await client.get("/api/v1/admin/super/packages")).status_code == 401
    assert (await client.get("/api/v1/admin/super/packages", headers=ADMIN)).status_code == 401
    ok = await client.get("/api/v1/admin/super/packages", headers=SUPER_H)
    assert ok.status_code == 200 and ok.json()["data"]["tiers"] == ["basic", "pro", "flagship"]


async def test_super_api_manage_links_auto_and_send(client, notifier):
    r = await client.post("/api/v1/admin/super/packages/files", headers=SUPER_H,
                          json={"tier": "basic", "title": "Panduan Online", "url": "https://example.com/p"})
    assert r.status_code == 201
    fid = r.json()["data"]["id"]
    bad = await client.post("/api/v1/admin/super/packages/files", headers=SUPER_H,
                            json={"tier": "basic", "title": "Jahat", "url": "http://example.com/p"})
    assert bad.status_code == 422

    auto = await client.put("/api/v1/admin/super/packages/auto", headers=SUPER_H, json={"tier": "basic", "on": True})
    assert auto.json()["data"]["basic"] is True

    sent = await client.post("/api/v1/admin/super/packages/send", headers=SUPER_H, json={"tier": "basic", "tg_id": 4242})
    assert sent.json()["data"]["files"] == 1 and any("https://example.com/p" in m for _, m in notifier.messages)
    both = await client.post("/api/v1/admin/super/packages/send", headers=SUPER_H, json={"tier": "basic"})
    assert both.status_code == 422

    assert (await client.delete(f"/api/v1/admin/super/packages/files/{fid}", headers=SUPER_H)).status_code == 200
    assert (await client.delete(f"/api/v1/admin/super/packages/files/{fid}", headers=SUPER_H)).status_code == 404


async def test_dashboard_session_roles(client):
    admin = await client.post("/api/v1/admin/session", json={"token": "admin-token-for-tests-abcdefghijkl"})
    assert admin.json()["data"]["role"] == "admin"
    assert (await client.get("/api/v1/admin/super/packages")).status_code == 403  # sesi admin biasa

    sup = await client.post("/api/v1/admin/session", json={"token": SUPER_TOKEN})
    assert sup.status_code == 200 and sup.json()["data"]["role"] == "super"
    csrf = sup.json()["data"]["csrf"]
    assert (await client.get("/api/v1/admin/super/packages")).status_code == 200
    assert (await client.get("/api/v1/admin/stats")).status_code == 200  # superadmin juga boleh area admin
    nocsrf = await client.put("/api/v1/admin/super/packages/auto", json={"tier": "pro", "on": True})
    assert nocsrf.status_code == 403
    withcsrf = await client.put("/api/v1/admin/super/packages/auto", json={"tier": "pro", "on": True}, headers={"X-CSRF-Token": csrf})
    assert withcsrf.status_code == 200


async def test_superadmin_token_must_differ_from_admin_token(settings):
    with pytest.raises(Exception, match="berbeda"):
        make_settings(database_url=settings.database_url, superadmin_api_token="admin-token-for-tests-abcdefghijkl")
