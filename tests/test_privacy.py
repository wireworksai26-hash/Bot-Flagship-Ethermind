import pytest
from sqlalchemy import select

from app.errors import ConflictError, Forbidden, NotFoundError
from app.models import AuditLog, LoyaltyEvent, Order, ServiceRequest, Ticket, User
from app.services import service_requests as sr
from app.services.ai import answer_question
from app.services.loyalty import checkin
from app.services.orders import ItemRequest, create_order
from app.services.payments import confirm_payment
from app.services.privacy import anonymize_user
from tests.test_api import ADMIN, client, ctx, make_order, tma  # noqa: F401


async def _populate(db, settings, uid):
    async with db.begin() as s:
        u = await s.get(User, uid)
        await sr.create_service_request(
            s, settings, u, category="setup_bot", title="Judul rahasia", details="Detail yang sensitif sekali.",
            budget_idr=None, contact="0812-3456-7890",
        )
        await answer_question(s, settings, u, "Pertanyaan pribadi saya tentang apa saja")
        await checkin(s, settings, u)


async def test_anonymize_removes_personal_data_but_keeps_ledger(db, settings, seeded):
    await _populate(db, settings, seeded["u1"])
    async with db.begin() as s:
        u = await s.get(User, seeded["u1"])
        order = await create_order(s, settings, u, [ItemRequest(seeded["link"], 1)], "IDR")
        await confirm_payment(s, provider="qris", event_id="e1", order_public_id=order.public_id, amount=order.total, currency="IDR")
        order.status = "fulfilled"
        pid = order.public_id
    async with db.begin() as s:
        user = await anonymize_user(s, 1001, "admin")
        assert user.tg_id == -user.id and user.username is None and user.first_name == "Pengguna terhapus"
    async with db.session() as s:
        req = await s.scalar(select(ServiceRequest))
        assert (req.contact, req.details, req.title) == ("[dihapus]",) * 3
        assert (await s.scalar(select(Ticket))).question == "[dihapus]"
        assert (await s.scalars(select(LoyaltyEvent))).all() == []
        assert (await s.scalar(select(Order).where(Order.public_id == pid))).total == 50_000
        assert "user:1001" not in {a.actor for a in (await s.scalars(select(AuditLog))).all()}


async def test_anonymize_blocked_by_open_orders_and_unknown_user(db, settings, seeded):
    async with db.begin() as s:
        u = await s.get(User, seeded["u1"])
        await create_order(s, settings, u, [ItemRequest(seeded["link"], 1)], "IDR")
    async with db.begin() as s:
        with pytest.raises(ConflictError) as exc:
            await anonymize_user(s, 1001, "admin")
        assert exc.value.code == "open_orders"
    async with db.begin() as s:
        with pytest.raises(NotFoundError):
            await anonymize_user(s, 424242, "admin")


async def test_self_service_blocked_for_banned_user_and_not_repeatable(db, settings, seeded):
    async with db.begin() as s:
        (await s.get(User, seeded["u2"])).is_banned = True
    async with db.begin() as s:
        with pytest.raises(Forbidden):
            await anonymize_user(s, 1002, "user:1002", by_user=True)
    async with db.begin() as s:
        await anonymize_user(s, 1001, "admin")
    async with db.begin() as s:
        with pytest.raises(NotFoundError):
            await anonymize_user(s, -seeded["u1"], "admin")


async def test_anonymized_user_can_return_as_new_account(db, settings, seeded):
    from app.services.users import upsert_user

    async with db.begin() as s:
        await anonymize_user(s, 1001, "admin")
    async with db.begin() as s:
        fresh = await upsert_user(s, 1001, "budi", "Budi")
        assert fresh.id != seeded["u1"] and fresh.tg_id == 1001


async def test_admin_api_ban_anonymize_and_audit(client):
    await client.get("/api/v1/miniapp/me", headers=tma())
    assert (await client.post("/api/v1/admin/users/1001/ban", json={"banned": True}, headers=ADMIN)).json()["data"]["banned"] is True
    assert (await client.get("/api/v1/miniapp/me", headers=tma())).status_code == 403
    assert (await client.post("/api/v1/admin/users/1001/ban", json={"banned": False}, headers=ADMIN)).json()["data"]["banned"] is False
    assert (await client.post("/api/v1/admin/users/999999/ban", json={"banned": True}, headers=ADMIN)).status_code == 404
    assert (await client.post("/api/v1/admin/users/1001/ban", json={"banned": "yes"}, headers=ADMIN)).status_code == 422
    assert (await client.post("/api/v1/admin/users/1001/anonymize", headers=ADMIN)).status_code == 200
    assert (await client.post("/api/v1/admin/users/1001/anonymize", headers=ADMIN)).status_code == 404
    log = (await client.get("/api/v1/admin/audit?entity=user", headers=ADMIN)).json()
    assert {r["action"] for r in log["data"]} >= {"user.ban", "user.unban", "user.anonymize"}
    assert (await client.get("/api/v1/admin/audit?limit=1", headers=ADMIN)).json()["meta"]["next_cursor"]
    assert (await client.get("/api/v1/admin/audit")).status_code == 401


async def test_admin_api_anonymize_conflicts_with_open_order(client):
    await make_order(client, [("EBOOK", 1)])
    r = await client.post("/api/v1/admin/users/1001/anonymize", headers=ADMIN)
    assert r.status_code == 409 and r.json()["error"]["code"] == "open_orders"


async def test_refund_notifies_buyer(client, notifier):
    order = (await make_order(client, [("EBOOK", 1)])).json()["data"]
    await client.post("/api/v1/admin/dev/simulate-payment", json={"order_id": order["id"]}, headers=ADMIN)
    before = len(notifier.messages)
    await client.post(f"/api/v1/admin/orders/{order['id']}/refund", json={"manual_done": True}, headers=ADMIN)
    assert len(notifier.messages) == before + 1 and "refund" in notifier.messages[-1][1]


async def test_duplicate_charge_notifies_buyer(client, notifier):
    order = (await make_order(client, [("EBOOK", 1)])).json()["data"]
    await client.post("/api/v1/admin/dev/simulate-payment", json={"order_id": order["id"], "event_id": "A"}, headers=ADMIN)
    await client.post("/api/v1/admin/dev/simulate-payment", json={"order_id": order["id"], "event_id": "B"}, headers=ADMIN)
    assert any("pembayaran ganda" in m[1] for m in notifier.messages)
