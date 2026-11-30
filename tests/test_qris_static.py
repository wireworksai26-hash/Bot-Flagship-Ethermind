import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
import httpx

from app.config import ConfigError
from app.main import build_context, create_app
from app.payments.qris_static import crc16_ccitt, make_dynamic, parse_tlv, validate_static_payload
from tests.conftest import make_settings
from tests.test_api import ADMIN, client, ctx, make_order  # noqa: F401

# QRIS statis contoh (merchant fiktif), CRC valid.
_BODY = (
    "00020101021126610014COM.GO-JEK.WWW01189360091430846113150210G0846113150303UMI"
    "51440014ID.CO.QRIS.WWW0215ID10266208377690303UMI5204899953033605802ID"
    "5916Ethermind Agency6009PONTIANAK61057811362070703A016304"
)
STATIC = _BODY + crc16_ccitt(_BODY)


def test_crc_matches_real_merchant_qr():
    assert STATIC.endswith("0FC1")
    validate_static_payload(STATIC)


def test_make_dynamic_sets_amount_flag_and_valid_crc():
    dyn = make_dynamic(STATIC, 25_000)
    tags = dict(parse_tlv(dyn))
    assert tags["01"] == "12" and tags["54"] == "25000" and tags["53"] == "360"
    assert crc16_ccitt(dyn[:-4]) == dyn[-4:]
    order = [t for t, _ in parse_tlv(dyn)]
    assert order == sorted(order, key=int)  # urutan tag EMVCo terjaga
    assert tags["59"] == "Ethermind Agency" and tags["26"] == dict(parse_tlv(STATIC))["26"]


@pytest.mark.parametrize("amount", [0, -5, 1.5, True, "100"])
def test_make_dynamic_rejects_bad_amount(amount):
    with pytest.raises(Exception):
        make_dynamic(STATIC, amount)


def test_validate_rejects_broken_payloads():
    with pytest.raises(ValueError):
        validate_static_payload(STATIC[:-4] + "0000")
    with pytest.raises(ValueError):
        validate_static_payload("abc")
    with pytest.raises(ValueError):
        validate_static_payload(make_dynamic(STATIC, 1000))  # sudah dinamis


def test_config_requires_payload():
    with pytest.raises(Exception, match="QRIS_STATIC_PAYLOAD"):
        make_settings(payment_providers="qris_static")


@pytest_asyncio.fixture
async def qclient(db, settings, notifier, seeded):
    s = make_settings(payment_providers="qris_static,stars", qris_static_payload=STATIC, database_url=settings.database_url)
    ctx = build_context(s, db=db, notifier=notifier)
    app = create_app(s, ctx=ctx, run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://t") as c:
            yield c


async def test_order_gets_dynamic_qr_alerts_admin_and_manual_confirm(qclient, notifier):
    order = (await make_order(qclient, [("EBOOK", 1)])).json()["data"]
    assert order["payment"]["provider"] == "qris_static" and order["payment"]["has_qr"] is True
    assert order["payment"]["amount"] == 50_000
    assert any(order["id"] in a for a in notifier.alerts)

    r = await qclient.post(f"/api/v1/admin/orders/{order['id']}/mark-paid", headers=ADMIN)
    assert r.status_code == 200 and r.json()["data"]["status"] in ("paid", "fulfilled")
    assert "https://example.com/ebook" in notifier.messages[0][1]

    again = await qclient.post(f"/api/v1/admin/orders/{order['id']}/mark-paid", headers=ADMIN)
    assert again.status_code >= 400
    assert len(notifier.messages) == 1  # tidak terkirim dua kali


async def test_mark_paid_requires_admin_token(qclient):
    order = (await make_order(qclient, [("EBOOK", 1)])).json()["data"]
    r = await qclient.post(f"/api/v1/admin/orders/{order['id']}/mark-paid")
    assert r.status_code in (401, 403)


async def test_mark_paid_disabled_without_provider(client):
    order = (await make_order(client, [("EBOOK", 1)])).json()["data"]
    r = await client.post(f"/api/v1/admin/orders/{order['id']}/mark-paid", headers=ADMIN)
    assert r.status_code >= 400


@pytest_asyncio.fixture
async def qrig(db, settings, notifier, seeded):
    from app.bot.factory import build_dispatcher
    from tests.botkit import FakeSession, cb_update, make_bot

    s = make_settings(payment_providers="qris_static,stars", qris_static_payload=STATIC, database_url=settings.database_url)
    ctx = build_context(s, db=db, notifier=notifier)
    session = FakeSession()
    bot = make_bot(session)
    dp = build_dispatcher(ctx)

    class Rig:
        pass

    r = Rig()
    r.ctx, r.session, r.notifier = ctx, session, notifier

    async def tap(uid, data, name="Budi"):
        await dp.feed_update(bot, cb_update(uid, data, bot, name))

    r.tap = tap
    return r


async def _orders(db):
    from sqlalchemy import select
    from app.models import Order

    async with db.session() as s:
        return list((await s.scalars(select(Order).order_by(Order.id))).all())


async def test_buyer_says_paid_admin_gets_button_and_confirms(qrig, db):
    from tests.botkit import SendMessage

    await qrig.tap(1001, "buy:2:1:IDR")  # EBOOK
    order = (await _orders(db))[0]
    assert f"paid:{order.public_id}" in str(qrig.session.of(__import__("tests.botkit", fromlist=["SendPhoto"]).SendPhoto)[0].reply_markup)

    await qrig.tap(1001, f"paid:{order.public_id}")
    to_admin = [c for c in qrig.session.of(SendMessage) if c.chat_id == 999]
    assert len(to_admin) == 1 and order.public_id in to_admin[0].text and "1001" in to_admin[0].text
    assert f"apay:{order.public_id}" in str(to_admin[0].reply_markup)
    assert (await _orders(db))[0].status == "pending"  # klaim pembeli tidak mengubah status

    await qrig.tap(1001, f"paid:{order.public_id}")  # spam: tidak ada pesan kedua
    assert len([c for c in qrig.session.of(SendMessage) if c.chat_id == 999]) == 1

    await qrig.tap(999, f"apay:{order.public_id}", name="Admin")
    assert (await _orders(db))[0].status in ("paid", "fulfilled")
    assert qrig.notifier.messages and "https://example.com/ebook" in qrig.notifier.messages[0][1]


async def test_non_admin_cannot_confirm_and_other_buyer_cannot_claim(qrig, db):
    from tests.botkit import SendMessage

    await qrig.tap(1001, "buy:2:1:IDR")
    oid = (await _orders(db))[0].public_id
    await qrig.tap(1002, f"apay:{oid}", name="Sari")
    await qrig.tap(1002, f"paid:{oid}", name="Sari")
    assert (await _orders(db))[0].status == "pending"
    assert not [c for c in qrig.session.of(SendMessage) if c.chat_id == 999]
