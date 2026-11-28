import hashlib
import json
from datetime import timedelta

import httpx
import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from sqlalchemy import select

from app.clock import utcnow
from app.config import ConfigError, load_settings
from app.errors import BadSignature, PaymentError
from app.main import build_context, create_app
from app.models import ChargeRecord, Order
from app.payments.midtrans import MidtransQrisProvider
from tests.conftest import make_settings
from tests.test_api import ADMIN, make_order, tma

KEY = "SB-Mid-server-TESTKEY123456"


def sign(order_id, status_code, gross, key=KEY):
    return hashlib.sha512((order_id + status_code + gross + key).encode()).hexdigest()


def notif(order_id="ETH-ABCD2345", status="settlement", gross="50000.00", code="200", txid="tx-1", **extra):
    body = {
        "order_id": order_id, "status_code": code, "gross_amount": gross, "transaction_status": status,
        "transaction_id": txid, "signature_key": sign(order_id, code, gross), "currency": "IDR", "fraud_status": "accept",
    }
    body.update(extra)
    return body


class FakeOrder:
    public_id, total, currency = "ETH-ABCD2345", 50_000, "IDR"
    expires_at = None


def order_obj():
    o = FakeOrder()
    o.expires_at = utcnow() + timedelta(minutes=30)
    return o


def provider(handler):
    return MidtransQrisProvider(KEY, transport=httpx.MockTransport(handler))


async def test_create_charge_sends_documented_request_and_parses_qr():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"], seen["auth"] = str(request.url), request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"status_code": "201", "transaction_id": "tx-9", "qr_string": "00020101...", "transaction_status": "pending"})

    charge = await provider(handler).create_charge(order_obj())
    assert seen["url"] == "https://api.sandbox.midtrans.com/v2/charge"
    import base64

    assert base64.b64decode(seen["auth"].split()[1]).decode() == KEY + ":"
    b = seen["body"]
    assert b["payment_type"] == "qris" and b["qris"] == {"acquirer": "gopay"}
    assert b["transaction_details"] == {"order_id": "ETH-ABCD2345", "gross_amount": 50000}
    assert b["custom_expiry"]["unit"] == "minute" and 29 <= b["custom_expiry"]["expiry_duration"] <= 30
    assert charge.qr_payload == "00020101..." and charge.reference == "tx-9" and charge.amount == 50_000


@pytest.mark.parametrize(
    "response,code",
    [
        (httpx.Response(200, json={"status_code": "406", "status_message": "duplicate"}), "duplicate_order"),
        (httpx.Response(200, json={"status_code": "401", "status_message": "denied"}), "gateway_rejected"),
        (httpx.Response(500, text="boom"), "gateway_error"),
        (httpx.Response(200, json=["x"]), "gateway_error"),
        (httpx.Response(200, json={"status_code": "201"}), "gateway_error"),
    ],
)
async def test_create_charge_errors_are_mapped(response, code):
    with pytest.raises(PaymentError) as exc:
        await provider(lambda r: response).create_charge(order_obj())
    assert exc.value.code == code


async def test_create_charge_network_failure_is_unavailable():
    def handler(request):
        raise httpx.ConnectTimeout("timeout")

    with pytest.raises(PaymentError) as exc:
        await provider(handler).create_charge(order_obj())
    assert exc.value.code == "gateway_unavailable"


async def test_create_charge_rejects_non_idr():
    o = order_obj()
    o.currency = "XTR"
    with pytest.raises(PaymentError):
        await provider(lambda r: httpx.Response(200)).create_charge(o)


def verify(body, p=None):
    return (p or MidtransQrisProvider(KEY)).verify_webhook({}, json.dumps(body).encode())


def test_webhook_paid_event_mapping():
    ev = verify(notif())
    assert (ev.status, ev.amount, ev.currency, ev.order_public_id) == ("paid", 50_000, "IDR", "ETH-ABCD2345")
    assert ev.event_id == "tx-1:settlement"


@pytest.mark.parametrize(
    "status,expected",
    [("pending", "pending"), ("expire", "expired"), ("cancel", "failed"), ("deny", "failed"), ("failure", "failed"), ("capture", "paid"), ("refund", "pending")],
)
def test_webhook_status_mapping(status, expected):
    assert verify(notif(status=status)).status == expected


def test_webhook_fraud_challenge_is_not_paid():
    assert verify(notif(fraud_status="challenge")).status == "pending"
    assert verify(notif(fraud_status="deny")).status == "pending"


def test_webhook_bad_signature_and_tampered_amount():
    body = notif()
    body["signature_key"] = "0" * 128
    with pytest.raises(BadSignature):
        verify(body)
    tampered = notif()
    tampered["gross_amount"] = "1.00"
    with pytest.raises(BadSignature):
        verify(tampered)
    with pytest.raises(BadSignature):
        verify(notif(), MidtransQrisProvider("other-key"))


@pytest.mark.parametrize(
    "patch",
    [{"gross_amount": "abc"}, {"gross_amount": "100.50"}, {"gross_amount": "0.00"}, {"gross_amount": "-5.00"}, {"gross_amount": "NaN"}, {"currency": "USD"}],
)
def test_webhook_amount_and_currency_validation(patch):
    body = notif()
    body.update(patch)
    if "gross_amount" in patch:
        body["signature_key"] = sign(body["order_id"], body["status_code"], body["gross_amount"])
    with pytest.raises(PaymentError):
        verify(body)


@pytest.mark.parametrize("missing", ["order_id", "status_code", "gross_amount", "signature_key", "transaction_status", "transaction_id"])
def test_webhook_missing_or_wrong_typed_fields(missing):
    body = notif()
    body.pop(missing)
    with pytest.raises(PaymentError):
        verify(body)
    body = notif()
    body[missing] = 123
    with pytest.raises(PaymentError):
        verify(body)


def test_webhook_non_json_and_non_object():
    p = MidtransQrisProvider(KEY)
    for raw in (b"not json", b"[1,2]", b"\xff\xfe"):
        with pytest.raises(PaymentError):
            p.verify_webhook({}, raw)


def test_distinct_notifications_have_distinct_event_ids():
    a = verify(notif(status="pending", txid="t1")).event_id
    b = verify(notif(status="settlement", txid="t1")).event_id
    assert a != b


def test_config_requires_server_key_and_blocks_sandbox_in_prod():
    with pytest.raises(ConfigError):
        load_settings(_env_file=None, payment_providers="midtrans")
    with pytest.raises(ConfigError):
        load_settings(
            _env_file=None, app_env="prod", payment_providers="midtrans", midtrans_server_key=KEY, bot_token="1:x",
            telegram_webhook_secret="s" * 20, admin_api_token="x" * 30, public_base_url="https://a.b",
        )
    ok = load_settings(
        _env_file=None, app_env="prod", payment_providers="midtrans", midtrans_server_key=KEY,
        midtrans_base_url="https://api.midtrans.com", bot_token="1:x", telegram_webhook_secret="s" * 20,
        admin_api_token="x" * 30, public_base_url="https://a.b",
    )
    assert ok.provider_names == ["midtrans"]


@pytest_asyncio.fixture
async def mid_client(db, notifier, seeded, tmp_path):
    settings = make_settings(tmp_path, payment_providers="midtrans,stars", midtrans_server_key=KEY)
    calls = []

    def handler(request):
        calls.append(json.loads(request.content)["transaction_details"]["order_id"])
        return httpx.Response(200, json={"status_code": "201", "transaction_id": f"tx-{len(calls)}", "qr_string": "00020101021226..."})

    ctx = build_context(settings, db=db, notifier=notifier)
    ctx.providers["midtrans"] = MidtransQrisProvider(KEY, transport=httpx.MockTransport(handler))
    app = create_app(settings, ctx=ctx, run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://t") as c:
            c.gateway_calls, c.ctx = calls, ctx
            yield c


async def test_end_to_end_midtrans_payment_through_webhook(mid_client, notifier):
    order = (await make_order(mid_client, [("KEY-1", 1)])).json()["data"]
    assert order["payment"]["provider"] == "midtrans" and order["payment"]["has_qr"]
    for _ in range(2):
        assert (await mid_client.get(f"/api/v1/miniapp/orders/{order['id']}/qr.png", headers=tma())).status_code == 200
    assert mid_client.gateway_calls == [order["id"]]
    pending = notif(order["id"], status="pending", gross=f"{order['total']}.00", code="201", txid="tx-1")
    r0 = await mid_client.post("/webhooks/payments/midtrans", json=pending)
    assert r0.json()["outcome"] == "ignored_pending"
    paid = notif(order["id"], status="settlement", gross=f"{order['total']}.00", code="200", txid="tx-1")
    r1 = await mid_client.post("/webhooks/payments/midtrans", json=paid)
    r2 = await mid_client.post("/webhooks/payments/midtrans", json=paid)
    assert r1.json()["outcome"] == "confirmed" and r2.json()["outcome"] == "duplicate_event"
    assert len([m for m in notifier.messages if "KEY-AAA" in m[1]]) == 1
    assert (await mid_client.get(f"/api/v1/miniapp/orders/{order['id']}", headers=tma())).json()["data"]["status"] == "fulfilled"


async def test_midtrans_webhook_rejects_forged_notification(mid_client):
    order = (await make_order(mid_client, [("EBOOK", 1)])).json()["data"]
    forged = notif(order["id"], gross=f"{order['total']}.00")
    forged["signature_key"] = "f" * 128
    r = await mid_client.post("/webhooks/payments/midtrans", json=forged)
    assert r.status_code == 400
    assert (await mid_client.get(f"/api/v1/miniapp/orders/{order['id']}", headers=tma())).json()["data"]["status"] == "pending"


async def test_midtrans_underpayment_goes_to_review(mid_client, notifier):
    order = (await make_order(mid_client, [("EBOOK", 1)])).json()["data"]
    low = notif(order["id"], gross="1000.00")
    r = await mid_client.post("/webhooks/payments/midtrans", json=low)
    assert r.json()["outcome"] == "needs_review"
    assert (await mid_client.get(f"/api/v1/admin/orders/{order['id']}", headers=ADMIN)).json()["data"]["status"] == "needs_review"


async def test_gateway_failure_cancels_order_and_releases_stock(db, notifier, seeded, tmp_path):
    settings = make_settings(tmp_path, payment_providers="midtrans", midtrans_server_key=KEY)

    def handler(request):
        return httpx.Response(200, json={"status_code": "500", "status_message": "internal"})

    ctx = build_context(settings, db=db, notifier=notifier)
    ctx.providers["midtrans"] = MidtransQrisProvider(KEY, transport=httpx.MockTransport(handler))
    app = create_app(settings, ctx=ctx, run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://t") as c:
            r = await make_order(c, [("KEY-1", 2)])
            assert r.status_code == 400 and r.json()["error"]["code"] == "gateway_rejected"
    async with db.session() as s:
        assert (await s.scalar(select(Order))).status == "cancelled"
        assert (await s.scalar(select(ChargeRecord))) is None
    from app.services.catalog import available_stock

    async with db.session() as s:
        assert await available_stock(s, seeded["key"]) == 3
