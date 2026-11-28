import json
import time

import httpx
import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager

from app.main import build_context, create_app
from app.security import build_init_data, sign_payload
from app.services.ai import ingest_document
from tests.conftest import BOT_TOKEN, make_settings

ADMIN = {"Authorization": "Bearer admin-token-for-tests-abcdefghijkl"}
SECRET = "payment-secret-for-tests-abcdefghij"


@pytest_asyncio.fixture
async def ctx(db, settings, notifier):
    return build_context(settings, db=db, notifier=notifier)


@pytest_asyncio.fixture
async def client(ctx, seeded):
    app = create_app(ctx.settings, ctx=ctx, run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://test") as c:
            yield c


def signed(body: dict, *, ts=None, secret=SECRET):
    raw = json.dumps(body).encode()
    ts = int(time.time()) if ts is None else ts
    return raw, {"X-Timestamp": str(ts), "X-Signature": sign_payload(secret, ts, raw), "Content-Type": "application/json"}


def tma(tg_id=1001, name="Budi", **kw):
    return {"Authorization": "tma " + build_init_data({"id": tg_id, "first_name": name, "username": name.lower()}, BOT_TOKEN, **kw)}


async def make_order(client, skus, currency="IDR", headers=None):
    r = await client.post(
        "/api/v1/miniapp/orders", json={"items": [{"sku": s, "qty": q} for s, q in skus], "currency": currency}, headers=headers or tma()
    )
    return r


async def test_health_and_headers(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-request-id"]


async def test_unknown_route_uses_error_envelope(client):
    r = await client.get("/nope")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


async def test_admin_requires_valid_bearer(client):
    assert (await client.get("/api/v1/admin/stats")).status_code == 401
    assert (await client.get("/api/v1/admin/stats", headers={"Authorization": "Bearer wrong"})).status_code == 401
    assert (await client.get("/api/v1/admin/stats", headers={"Authorization": "Basic abc"})).status_code == 401
    r = await client.get("/api/v1/admin/stats", headers=ADMIN)
    assert r.status_code == 200 and "shop" in r.json()["data"]["features"]


async def test_admin_bruteforce_is_rate_limited(client):
    codes = [(await client.get("/api/v1/admin/stats", headers={"Authorization": f"Bearer guess{i}"})).status_code for i in range(12)]
    assert 429 in codes and codes[:10] == [401] * 10
    assert (await client.get("/api/v1/admin/stats", headers=ADMIN)).status_code == 200


async def test_validation_error_envelope_does_not_echo_input(client):
    r = await client.post("/api/v1/admin/products", json={"sku": "X", "name": "SECRET-VALUE-123", "price_idr": "abc", "bogus": 1}, headers=ADMIN)
    assert r.status_code == 422
    body = r.text
    assert "SECRET-VALUE-123" not in body and r.json()["error"]["code"] == "validation_error"


async def test_oversized_body_rejected(client):
    r = await client.post("/api/v1/admin/products", content=b"x" * 2_000_000, headers={**ADMIN, "Content-Type": "application/json"})
    assert r.status_code == 413


async def test_payment_webhook_happy_path_delivers_once(client, ctx, notifier, seeded):
    r = await make_order(client, [("KEY-1", 1)])
    assert r.status_code == 201, r.text
    order = r.json()["data"]
    body, headers = signed({"event_id": "gw-1", "order_id": order["id"], "amount": order["total"], "currency": "IDR", "status": "paid"})
    first = await client.post("/webhooks/payments/mock", content=body, headers=headers)
    assert first.status_code == 200 and first.json()["outcome"] == "confirmed"
    replay = await client.post("/webhooks/payments/mock", content=body, headers=headers)
    assert replay.status_code == 200 and replay.json()["outcome"] == "duplicate_event"
    assert len(notifier.messages) == 1 and "KEY-AAA" in notifier.messages[0][1]
    got = await client.get(f"/api/v1/miniapp/orders/{order['id']}", headers=tma())
    assert got.json()["data"]["status"] == "fulfilled"


async def test_webhook_rejects_bad_or_stale_signature(client):
    body, headers = signed({"event_id": "e", "order_id": "ETH-AAAAAAAA", "amount": 1000, "currency": "IDR", "status": "paid"})
    bad = {**headers, "X-Signature": "0" * 64}
    assert (await client.post("/webhooks/payments/mock", content=body, headers=bad)).status_code == 400
    body2, stale = signed({"event_id": "e", "order_id": "ETH-AAAAAAAA", "amount": 1000, "currency": "IDR", "status": "paid"}, ts=int(time.time()) - 3600)
    assert (await client.post("/webhooks/payments/mock", content=body2, headers=stale)).status_code == 400
    body3, wrong = signed({"event_id": "e", "order_id": "x", "amount": 1000, "currency": "IDR", "status": "paid"}, secret="other-secret")
    assert (await client.post("/webhooks/payments/mock", content=body3, headers=wrong)).status_code == 400
    assert (await client.post("/webhooks/payments/mock", content=body)).status_code == 400


async def test_webhook_tampered_body_rejected(client):
    body, headers = signed({"event_id": "e", "order_id": "ETH-AAAAAAAA", "amount": 1000, "currency": "IDR", "status": "paid"})
    tampered = body.replace(b"1000", b"1")
    assert (await client.post("/webhooks/payments/mock", content=tampered, headers=headers)).status_code == 400


@pytest.mark.parametrize(
    "patch",
    [{"amount": -5}, {"amount": 10.5}, {"amount": True}, {"currency": "USD"}, {"status": "weird"}, {"event_id": ""}, {"order_id": 5}],
)
async def test_webhook_payload_validation(client, patch):
    payload = {"event_id": "e", "order_id": "ETH-AAAAAAAA", "amount": 1000, "currency": "IDR", "status": "paid", **patch}
    body, headers = signed(payload)
    r = await client.post("/webhooks/payments/mock", content=body, headers=headers)
    assert r.status_code == 400 and r.json()["error"]["code"] == "payment_error"


async def test_non_json_signed_body_rejected(client):
    raw = b"not json"
    ts = int(time.time())
    headers = {"X-Timestamp": str(ts), "X-Signature": sign_payload(SECRET, ts, raw)}
    assert (await client.post("/webhooks/payments/mock", content=raw, headers=headers)).status_code == 400


async def test_webhook_unknown_and_stars_provider_404(client):
    body, headers = signed({"event_id": "e"})
    assert (await client.post("/webhooks/payments/nope", content=body, headers=headers)).status_code == 404
    assert (await client.post("/webhooks/payments/stars", content=body, headers=headers)).status_code == 404


async def test_webhook_wrong_amount_alerts_admin_and_does_not_deliver(client, notifier):
    r = await make_order(client, [("KEY-1", 1)])
    order = r.json()["data"]
    body, headers = signed({"event_id": "gw-x", "order_id": order["id"], "amount": order["total"] - 1, "currency": "IDR", "status": "paid"})
    res = await client.post("/webhooks/payments/mock", content=body, headers=headers)
    assert res.json()["outcome"] == "needs_review"
    assert notifier.alerts and len(notifier.messages) == 1 and "ditinjau admin" in notifier.messages[0][1]
    assert "KEY-AAA" not in notifier.messages[0][1]
    detail = await client.get(f"/api/v1/admin/orders/{order['id']}", headers=ADMIN)
    assert detail.json()["data"]["status"] == "needs_review" and detail.json()["data"]["needs_refund"] is True


async def test_failed_and_expired_webhook_events_are_ignored(client):
    r = await make_order(client, [("EBOOK", 1)])
    order = r.json()["data"]
    body, headers = signed({"event_id": "f1", "order_id": order["id"], "amount": order["total"], "currency": "IDR", "status": "failed"})
    res = await client.post("/webhooks/payments/mock", content=body, headers=headers)
    assert res.json()["outcome"] == "ignored_failed"
    detail = await client.get(f"/api/v1/admin/orders/{order['id']}", headers=ADMIN)
    assert detail.json()["data"]["status"] == "pending"


async def test_admin_review_approve_then_refund_flow(client, notifier):
    order = (await make_order(client, [("KEY-1", 1)])).json()["data"]
    body, headers = signed({"event_id": "over", "order_id": order["id"], "amount": order["total"] + 500, "currency": "IDR", "status": "paid"})
    await client.post("/webhooks/payments/mock", content=body, headers=headers)
    approved = await client.post(f"/api/v1/admin/orders/{order['id']}/approve", headers=ADMIN)
    assert approved.status_code == 200 and approved.json()["data"]["status"] == "fulfilled"
    assert len(notifier.messages) == 2 and "KEY-AAA" in notifier.messages[-1][1]
    refund = await client.post(f"/api/v1/admin/orders/{order['id']}/refund", headers=ADMIN)
    assert refund.status_code == 409 and refund.json()["error"]["code"] == "manual_refund"
    done = await client.post(f"/api/v1/admin/orders/{order['id']}/refund", json={"manual_done": True}, headers=ADMIN)
    assert done.status_code == 200 and done.json()["data"]["status"] == "refunded"
    again = await client.post(f"/api/v1/admin/orders/{order['id']}/refund", json={"manual_done": True}, headers=ADMIN)
    assert again.status_code == 409


async def test_admin_product_stock_and_stats(client):
    r = await client.post(
        "/api/v1/admin/products",
        json={"sku": "NEWKEY", "name": "Kunci Baru", "price_idr": 20000, "kind": "key"},
        headers=ADMIN,
    )
    assert r.status_code == 201
    s = await client.post("/api/v1/admin/products/NEWKEY/stock", json={"secrets": ["a1", "a1", "b2"]}, headers=ADMIN)
    assert s.json()["data"] == {"added": 2, "duplicates": 1, "rejected": 0, "available": 2}
    stats = (await client.get("/api/v1/admin/stats", headers=ADMIN)).json()["data"]
    assert {"sku": "NEWKEY", "available": 2} in stats["low_stock"]
    assert (await client.post("/api/v1/admin/products/NOSUCH/stock", json={"secrets": ["x"]}, headers=ADMIN)).status_code == 404


async def test_admin_order_list_pagination_and_filters(client):
    for qty in (1, 2, 3):
        await make_order(client, [("EBOOK", qty)], headers=tma(1002, "Sari"))
    page1 = (await client.get("/api/v1/admin/orders?limit=2", headers=ADMIN)).json()
    assert len(page1["data"]) == 2 and page1["meta"]["next_cursor"]
    page2 = (await client.get(f"/api/v1/admin/orders?limit=2&before_id={page1['meta']['next_cursor']}", headers=ADMIN)).json()
    assert len(page2["data"]) == 1 and page2["meta"]["next_cursor"] is None
    assert (await client.get("/api/v1/admin/orders?status=bogus", headers=ADMIN)).status_code == 422
    assert (await client.get("/api/v1/admin/orders?limit=1000", headers=ADMIN)).status_code == 422


async def test_ticket_flow_and_knowledge(client, notifier, ctx):
    k = await client.post("/api/v1/admin/knowledge", json={"title": "FAQ", "content": "Jam buka Senin sampai Jumat pukul 09.00 WIB."}, headers=ADMIN)
    assert k.status_code == 201 and k.json()["data"]["chunks"] >= 1
    async with ctx.db.begin() as s:
        from app.models import User
        from app.services.ai import answer_question

        u = await s.get(User, 1)
        ans = await answer_question(s, ctx.settings, u, "Apakah menjual perangkat keras komputer?")
    listing = (await client.get("/api/v1/admin/tickets", headers=ADMIN)).json()["data"]
    assert listing[0]["id"] == ans.ticket_id
    r = await client.post(f"/api/v1/admin/tickets/{ans.ticket_id}/answer", json={"answer": "Belum, kami fokus produk digital."}, headers=ADMIN)
    assert r.status_code == 200 and r.json()["meta"]["notified"] is True and "fokus produk digital" in notifier.messages[-1][1]
    assert (await client.post(f"/api/v1/admin/tickets/{ans.ticket_id}/answer", json={"answer": "lagi"}, headers=ADMIN)).status_code == 409


async def test_service_request_admin_update_notifies(client, ctx, notifier, seeded):
    from app.models import User
    from app.services import service_requests as sr

    async with ctx.db.begin() as s:
        u = await s.get(User, seeded["u1"])
        req = await sr.create_service_request(s, ctx.settings, u, category="setup_bot", title="Bot toko", details="Detail kebutuhan bot toko saya.", budget_idr=None, contact="@budi")
    r = await client.patch(f"/api/v1/admin/service-requests/{req.public_id}", json={"status": "quoted", "note": "Rp1,5 juta"}, headers=ADMIN)
    assert r.status_code == 200 and "quoted" in notifier.messages[-1][1]
    assert (await client.patch(f"/api/v1/admin/service-requests/{req.public_id}", json={"status": "done"}, headers=ADMIN)).status_code == 409


async def test_simulate_payment_dev_endpoint(client, notifier):
    order = (await make_order(client, [("EBOOK", 1)])).json()["data"]
    r = await client.post("/api/v1/admin/dev/simulate-payment", json={"order_id": order["id"]}, headers=ADMIN)
    assert r.json()["data"]["outcome"] == "confirmed" and "https://example.com/ebook" in notifier.messages[0][1]


async def test_sweep_endpoint_expires_orders(client, ctx):
    order = (await make_order(client, [("KEY-1", 3)])).json()["data"]
    from datetime import timedelta
    from sqlalchemy import update
    from app.clock import utcnow
    from app.models import Order

    async with ctx.db.begin() as s:
        await s.execute(update(Order).values(expires_at=utcnow() - timedelta(minutes=1)))
    r = await client.post("/api/v1/admin/ops/sweep", headers=ADMIN)
    assert r.json()["data"]["expired"] == 1
    assert (await client.get(f"/api/v1/miniapp/orders/{order['id']}", headers=tma())).json()["data"]["status"] == "expired"


# --- Mini app ---------------------------------------------------------------------------------


async def test_miniapp_requires_valid_init_data(client):
    assert (await client.get("/api/v1/miniapp/products")).status_code == 401
    assert (await client.get("/api/v1/miniapp/products", headers={"Authorization": "Bearer x"})).status_code == 401
    assert (await client.get("/api/v1/miniapp/products", headers={"Authorization": "tma garbage"})).status_code == 401
    good = tma()
    tampered = {"Authorization": good["Authorization"].replace("Budi", "Evil")}
    assert (await client.get("/api/v1/miniapp/products", headers=tampered)).status_code == 401
    other_bot = {"Authorization": "tma " + build_init_data({"id": 1001, "first_name": "Budi"}, "999:OTHER")}
    assert (await client.get("/api/v1/miniapp/products", headers=other_bot)).status_code == 401
    old = tma(auth_date=int(time.time()) - 7200)
    assert (await client.get("/api/v1/miniapp/products", headers=old)).status_code == 401
    future = tma(auth_date=int(time.time()) + 3600)
    assert (await client.get("/api/v1/miniapp/products", headers=future)).status_code == 401


async def test_miniapp_catalog_hides_payload_and_shows_stock(client):
    r = await client.get("/api/v1/miniapp/products", headers=tma())
    items = {p["sku"]: p for p in r.json()["data"]}
    assert items["KEY-1"]["stock"] == 3 and items["EBOOK"]["stock"] is None
    assert "payload" not in items["EBOOK"] and "secret" not in r.text


async def test_miniapp_order_flow_and_isolation(client):
    r = await make_order(client, [("EBOOK", 2)])
    assert r.status_code == 201 and r.headers["location"].endswith(r.json()["data"]["id"])
    data = r.json()["data"]
    assert data["total"] == 100_000 and data["payment"]["has_qr"] is True and data["status"] == "pending"
    other = await client.get(f"/api/v1/miniapp/orders/{data['id']}", headers=tma(1002, "Sari"))
    assert other.status_code == 404
    mine = await client.get("/api/v1/miniapp/orders", headers=tma())
    assert [o["id"] for o in mine.json()["data"]] == [data["id"]]
    cancelled = await client.post(f"/api/v1/miniapp/orders/{data['id']}/cancel", headers=tma())
    assert cancelled.json()["data"]["status"] == "cancelled"
    assert (await client.post(f"/api/v1/miniapp/orders/{data['id']}/cancel", headers=tma())).status_code == 409


@pytest.mark.parametrize(
    "payload",
    [
        {"items": [], "currency": "IDR"},
        {"items": [{"sku": "EBOOK", "qty": 0}], "currency": "IDR"},
        {"items": [{"sku": "EBOOK", "qty": "2"}], "currency": "IDR"},
        {"items": [{"sku": "EBOOK", "qty": 1, "price": 1}], "currency": "IDR"},
        {"items": [{"sku": "EBOOK", "qty": 1}], "currency": "USD"},
    ],
)
async def test_miniapp_order_input_validation(client, payload):
    r = await client.post("/api/v1/miniapp/orders", json=payload, headers=tma())
    assert r.status_code == 422


async def test_miniapp_price_cannot_be_chosen_by_client(client):
    r = await client.post("/api/v1/miniapp/orders", json={"items": [{"sku": "EBOOK", "qty": 1, "unit_price": 1}], "currency": "IDR"}, headers=tma())
    assert r.status_code == 422
    ok = await make_order(client, [("EBOOK", 1)])
    assert ok.json()["data"]["total"] == 50_000


async def test_miniapp_unknown_sku_and_xtr_without_provider(client):
    assert (await make_order(client, [("NOPE", 1)])).status_code == 404
    r = await make_order(client, [("EBOOK", 1)], currency="XTR")
    assert r.status_code == 201 and r.json()["data"]["payment"]["provider"] == "stars" and r.json()["data"]["payment"]["has_qr"] is False


async def test_miniapp_out_of_stock_returns_409(client):
    assert (await make_order(client, [("KEY-1", 3)])).status_code == 201
    r = await make_order(client, [("KEY-1", 1)], headers=tma(1002, "Sari"))
    assert r.status_code == 409 and r.json()["error"]["code"] == "out_of_stock"


async def test_miniapp_qr_png(client):
    order = (await make_order(client, [("EBOOK", 1)])).json()["data"]
    r = await client.get(f"/api/v1/miniapp/orders/{order['id']}/qr.png", headers=tma())
    assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    await client.post(f"/api/v1/miniapp/orders/{order['id']}/cancel", headers=tma())
    assert (await client.get(f"/api/v1/miniapp/orders/{order['id']}/qr.png", headers=tma())).status_code == 404


async def test_miniapp_checkin_and_leaderboard(client):
    a = await client.post("/api/v1/miniapp/checkin", headers=tma())
    b = await client.post("/api/v1/miniapp/checkin", headers=tma())
    assert a.json()["data"]["awarded"] == 10 and b.json()["data"]["already"] is True
    assert (await client.get("/api/v1/miniapp/me", headers=tma())).json()["data"]["points"] == 10
    board = (await client.get("/api/v1/miniapp/leaderboard", headers=tma())).json()["data"]
    assert board[0] == {"name": "Budi", "points": 10}


async def test_miniapp_user_rate_limited(client, ctx):
    ctx.limiter.limit = 5
    codes = [(await client.get("/api/v1/miniapp/me", headers=tma())).status_code for _ in range(8)]
    assert codes[:5] == [200] * 5 and 429 in codes[5:]
    assert (await client.get("/api/v1/miniapp/me", headers=tma(1002, "Sari"))).status_code == 200


async def test_banned_user_blocked_in_miniapp(client, ctx):
    from app.services.users import set_banned

    await client.get("/api/v1/miniapp/me", headers=tma())
    async with ctx.db.begin() as s:
        await set_banned(s, 1001, True)
    assert (await client.get("/api/v1/miniapp/products", headers=tma())).status_code == 403


async def test_miniapp_disabled_for_basic_tier(db, notifier, seeded, tmp_path):
    s = make_settings(tmp_path, tier="basic")
    ctx = build_context(s, db=db, notifier=notifier)
    app = create_app(s, ctx=ctx, run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://t") as c:
            assert (await c.get("/api/v1/miniapp/products", headers=tma())).status_code == 404
            assert (await c.get("/health")).json()["features"] == ["shop"]


# --- Webhook Telegram --------------------------------------------------------------------------


class FakeDispatcher:
    def __init__(self):
        self.updates, self.fail = [], False

    async def feed_update(self, bot, update):
        if self.fail:
            raise RuntimeError("boom")
        self.updates.append(update.update_id)


async def _tg_client(db, notifier, settings, dispatcher):
    ctx = build_context(settings, db=db, notifier=notifier, bot=object(), dispatcher=dispatcher)
    app = create_app(settings, ctx=ctx, run_workers=False)
    mgr = LifespanManager(app)
    await mgr.__aenter__()
    return mgr, httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://t")


async def test_telegram_webhook_secret_dedupe_and_retry(db, notifier, settings, seeded):
    disp = FakeDispatcher()
    mgr, c = await _tg_client(db, notifier, settings, disp)
    try:
        good = {"X-Telegram-Bot-Api-Secret-Token": "hook-secret-for-tests"}
        assert (await c.post("/webhooks/telegram", json={"update_id": 1})).status_code == 400
        assert (await c.post("/webhooks/telegram", json={"update_id": 1}, headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"})).status_code == 400
        r1 = await c.post("/webhooks/telegram", json={"update_id": 7}, headers=good)
        r2 = await c.post("/webhooks/telegram", json={"update_id": 7}, headers=good)
        assert r1.json() == {"ok": True} and r2.json() == {"ok": True, "duplicate": True}
        assert disp.updates == [7]
        disp.fail = True
        assert (await c.post("/webhooks/telegram", json={"update_id": 8}, headers=good)).status_code == 500
        disp.fail = False
        assert (await c.post("/webhooks/telegram", json={"update_id": 8}, headers=good)).json() == {"ok": True}
        assert disp.updates == [7, 8]
        assert (await c.post("/webhooks/telegram", content=b"{not json", headers=good)).status_code == 422
    finally:
        await c.aclose()
        await mgr.__aexit__(None, None, None)


async def test_telegram_webhook_disabled_without_bot(client):
    r = await client.post("/webhooks/telegram", json={"update_id": 1})
    assert r.status_code == 404


async def test_double_tap_checkout_reuses_pending_order_and_stock(client, ctx):
    first = await make_order(client, [("KEY-1", 2)])
    second = await make_order(client, [("KEY-1", 2)])
    assert first.json()["data"]["id"] == second.json()["data"]["id"]
    from app.services.catalog import available_stock

    async with ctx.db.session() as s:
        assert await available_stock(s, 1) == 1
    other_qty = await make_order(client, [("KEY-1", 1)])
    assert other_qty.json()["data"]["id"] != first.json()["data"]["id"]
    other_user = await make_order(client, [("EBOOK", 1)], headers=tma(1002, "Sari"))
    again = await make_order(client, [("EBOOK", 1)], headers=tma(1001, "Budi"))
    assert other_user.json()["data"]["id"] != again.json()["data"]["id"]


async def test_charge_is_stored_once_per_order(client, ctx):
    from sqlalchemy import func, select
    from app.models import ChargeRecord

    order = (await make_order(client, [("EBOOK", 1)])).json()["data"]
    for _ in range(3):
        assert (await client.get(f"/api/v1/miniapp/orders/{order['id']}/qr.png", headers=tma())).status_code == 200
    async with ctx.db.session() as s:
        assert await s.scalar(select(func.count(ChargeRecord.id))) == 1


async def test_concurrent_charge_creation_calls_gateway_once(db, settings, notifier, seeded):
    import asyncio

    from app.main import build_context
    from app.models import Order, User
    from app.payments.base import Charge
    from app.services import orders as osvc
    from app.services.charges import get_or_create_charge
    from app.services.orders import ItemRequest

    calls = []

    class SlowProvider:
        name, currencies, supports_webhook = "mock", ("IDR",), True

        async def create_charge(self, order):
            calls.append(order.public_id)
            await asyncio.sleep(0.05)
            return Charge("mock", order.public_id, order.total, "IDR", "bayar", "QR", None)

    c = build_context(settings, db=db, notifier=notifier)
    c.providers = {"mock": SlowProvider()}
    async with db.begin() as s:
        order = await osvc.create_order(s, settings, await s.get(User, seeded["u1"]), [ItemRequest(seeded["link"], 1)], "IDR")
    results = await asyncio.gather(*(get_or_create_charge(c, order) for _ in range(6)))
    assert len(calls) == 1 and all(r.qr_payload == "QR" for r in results)
