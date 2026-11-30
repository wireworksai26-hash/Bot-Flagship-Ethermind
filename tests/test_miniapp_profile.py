from tests.test_api import ADMIN, client, ctx, make_order, tma  # noqa: F401
from tests.test_qris_static import qclient  # noqa: F401
from app.services.paid_claim import reset_cooldowns


async def test_me_exposes_branding_and_username(client):
    r = await client.get("/api/v1/miniapp/me", headers=tma())
    data = r.json()["data"]
    assert data["store_name"] == "Ethermind" and data["tagline"]
    assert data["username"] == "budi" and data["support_username"] is None


async def test_profile_stats_count_paid_orders_only(client):
    empty = (await client.get("/api/v1/miniapp/profile", headers=tma())).json()["data"]
    assert empty["orders_total"] == 0 and empty["spent_idr"] == 0 and empty["orders_paid"] == 0

    paid = (await make_order(client, [("EBOOK", 1)])).json()["data"]
    await client.post("/api/v1/admin/dev/simulate-payment", json={"order_id": paid["id"]}, headers=ADMIN)
    pending = (await make_order(client, [("TPL", 1)])).json()["data"]
    assert pending["status"] == "pending"

    p = (await client.get("/api/v1/miniapp/profile", headers=tma())).json()["data"]
    assert p["orders_total"] == 2 and p["orders_paid"] == 1 and p["orders_open"] == 1
    assert p["spent_idr"] == 50_000 and p["points"] == 0
    assert p["tg_id"] == 1001 and p["member_since"]


async def test_profile_is_private_per_user(client):
    await make_order(client, [("EBOOK", 1)])
    other = (await client.get("/api/v1/miniapp/profile", headers=tma(1002, "Sari"))).json()["data"]
    assert other["orders_total"] == 0 and other["tg_id"] == 1002


async def test_profile_requires_telegram_auth(client):
    assert (await client.get("/api/v1/miniapp/profile")).status_code == 401


async def test_claim_paid_notifies_admin_once_and_keeps_order_pending(qclient, notifier):
    reset_cooldowns()
    order = (await make_order(qclient, [("EBOOK", 1)])).json()["data"]
    r = await qclient.post(f"/api/v1/miniapp/orders/{order['id']}/claim-paid", headers=tma())
    assert r.status_code == 200 and r.json()["data"]["result"] == "sent"
    claims = [a for a in notifier.alerts if "mengaku sudah bayar" in a]
    assert len(claims) == 1 and order["id"] in claims[0] and f"/bayar {order['id']}" in claims[0]

    again = await qclient.post(f"/api/v1/miniapp/orders/{order['id']}/claim-paid", headers=tma())
    assert again.json()["data"]["result"] == "cooldown"
    assert len([a for a in notifier.alerts if "mengaku sudah bayar" in a]) == 1

    detail = (await qclient.get(f"/api/v1/miniapp/orders/{order['id']}", headers=tma())).json()["data"]
    assert detail["status"] == "pending"


async def test_claim_paid_rejected_for_other_users_other_providers_and_paid_orders(client, qclient):
    reset_cooldowns()
    # provider mock (bukan qris_static)
    mock_order = (await make_order(client, [("EBOOK", 1)])).json()["data"]
    r = await client.post(f"/api/v1/miniapp/orders/{mock_order['id']}/claim-paid", headers=tma())
    assert r.status_code == 422

    order = (await make_order(qclient, [("EBOOK", 1)])).json()["data"]
    stranger = await qclient.post(f"/api/v1/miniapp/orders/{order['id']}/claim-paid", headers=tma(1002, "Sari"))
    assert stranger.status_code == 404

    await qclient.post(f"/api/v1/admin/orders/{order['id']}/mark-paid", headers=ADMIN)
    late = await qclient.post(f"/api/v1/miniapp/orders/{order['id']}/claim-paid", headers=tma())
    assert late.status_code == 422
