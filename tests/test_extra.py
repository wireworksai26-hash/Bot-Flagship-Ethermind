import asyncio
import time

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import SendMessage
from sqlalchemy import select

from app.bot.notifier import LogNotifier, TelegramNotifier, _split
from app.errors import ConflictError, DeliveryBlocked, DeliveryTransient, PaymentError, RateLimited, Unauthorized
from app.main import build_context
from app.models import Order
from app.payments.stars import StarsProvider
from app.security import RateLimiter, WebAppUser, build_init_data, check_bearer, verify_init_data
from app.services.admin_ops import fulfill_order, refund_order
from app.services.checkout import start_checkout
from app.services.payment_flow import process_confirmed_payment
from app.states import OrderStatus
from app.workers import run_once, worker_loop
from tests.conftest import BOT_TOKEN

M = SendMessage(chat_id=1, text="x")


class RaisingBot:
    def __init__(self, exc=None):
        self.exc, self.sent = exc, []

    async def send_message(self, chat_id, text, **kw):
        if self.exc:
            raise self.exc
        self.sent.append((chat_id, text))

    async def send_document(self, chat_id, file_id, **kw):
        if self.exc:
            raise self.exc


@pytest.mark.parametrize(
    "exc,expected",
    [
        (TelegramForbiddenError(M, "Forbidden: bot was blocked by the user"), DeliveryBlocked),
        (TelegramBadRequest(M, "Bad Request: chat not found"), DeliveryBlocked),
        (TelegramBadRequest(M, "Bad Request: user is deactivated"), DeliveryBlocked),
        (TelegramBadRequest(M, "Bad Request: message is too long"), DeliveryTransient),
        (TelegramRetryAfter(M, "Too Many Requests", 5), DeliveryTransient),
        (TelegramNetworkError(M, "timeout"), DeliveryTransient),
        (asyncio.TimeoutError(), DeliveryTransient),
    ],
)
async def test_notifier_maps_telegram_errors(exc, expected):
    n = TelegramNotifier(RaisingBot(exc), frozenset({1}))
    with pytest.raises(expected):
        await n.send_message(5, "hai")
    with pytest.raises(expected):
        await n.send_document(5, "FILE", "cap")


async def test_alert_admins_never_raises_and_reaches_every_admin():
    bot = RaisingBot()
    await TelegramNotifier(bot, frozenset({1, 2})).alert_admins("penting")
    assert sorted(c for c, _ in bot.sent) == [1, 2]
    await TelegramNotifier(RaisingBot(TelegramForbiddenError(M, "blocked")), frozenset({1})).alert_admins("x")


async def test_long_messages_are_split_without_loss():
    text = "\n".join(f"baris {i} " + "x" * 200 for i in range(60))
    parts = _split(text)
    assert len(parts) > 1 and all(len(p) <= 3900 for p in parts)
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")
    assert _split("x" * 9000)[0] == "x" * 3900
    bot = RaisingBot()
    await TelegramNotifier(bot, frozenset()).send_message(1, text)
    assert len(bot.sent) == len(parts)


async def test_log_notifier_records():
    n = LogNotifier()
    await n.send_message(1, "a")
    await n.alert_admins("b")
    assert n.messages == [(1, "a")] and n.alerts == ["b"]


class FailingProvider:
    name, currencies, supports_webhook = "mock", ("IDR",), True

    async def create_charge(self, order):
        raise RuntimeError("gateway down")


async def test_checkout_cancels_order_when_charge_creation_fails(db, settings, notifier, seeded):
    ctx = build_context(settings, db=db, notifier=notifier)
    ctx.providers = {"mock": FailingProvider()}
    with pytest.raises(RuntimeError):
        await start_checkout(ctx, WebAppUser(1001, "Budi", "budi", "id"), [("KEY-1", 2)], "IDR")
    async with db.session() as s:
        order = await s.scalar(select(Order))
        assert order.status == OrderStatus.CANCELLED
    from app.services.catalog import available_stock

    async with db.session() as s:
        assert await available_stock(s, seeded["key"]) == 3


async def test_checkout_without_provider_for_currency(db, settings, notifier, seeded):
    ctx = build_context(settings.model_copy(update={"payment_providers": "stars"}), db=db, notifier=notifier)
    from app.errors import ValidationFailed

    with pytest.raises(ValidationFailed):
        await start_checkout(ctx, WebAppUser(1001, "Budi", "budi", "id"), [("EBOOK", 1)], "IDR")


async def test_checkout_disabled_when_shop_feature_off(db, notifier, seeded, tmp_path):
    from app.errors import NotFoundError
    from tests.conftest import make_settings

    ctx = build_context(make_settings(tmp_path, tier="custom"), db=db, notifier=notifier)
    with pytest.raises(NotFoundError):
        await start_checkout(ctx, WebAppUser(1001, "Budi", "budi", "id"), [("EBOOK", 1)], "IDR")


async def _stars_paid_order(ctx, uid_tg=1001):
    r = await start_checkout(ctx, WebAppUser(uid_tg, "Budi", "budi", "id"), [("EBOOK", 1)], "XTR")
    await process_confirmed_payment(ctx, provider="stars", event_id="chg-1", order_public_id=r.order.public_id, amount=40, currency="XTR")
    return r.order.public_id


async def test_stars_refund_calls_telegram_then_marks_refunded(db, settings, notifier, seeded):
    calls = []

    async def refund_fn(tg_id, charge_id):
        calls.append((tg_id, charge_id))

    ctx = build_context(settings, db=db, notifier=notifier, stars_refund=refund_fn)
    pid = await _stars_paid_order(ctx)
    order = await refund_order(ctx, pid)
    assert order.status == OrderStatus.REFUNDED and calls == [(1001, "chg-1")]


async def test_failed_provider_refund_does_not_mark_refunded(db, settings, notifier, seeded):
    async def refund_fn(tg_id, charge_id):
        raise RuntimeError("telegram error")

    ctx = build_context(settings, db=db, notifier=notifier, stars_refund=refund_fn)
    pid = await _stars_paid_order(ctx)
    with pytest.raises(RuntimeError):
        await refund_order(ctx, pid)
    async with db.session() as s:
        assert (await s.scalar(select(Order).where(Order.public_id == pid))).status == OrderStatus.FULFILLED


async def test_stars_refund_without_bot_requires_manual(db, settings, notifier, seeded):
    ctx = build_context(settings, db=db, notifier=notifier)
    pid = await _stars_paid_order(ctx)
    with pytest.raises(ConflictError) as exc:
        await refund_order(ctx, pid)
    assert exc.value.code == "manual_refund"
    assert (await refund_order(ctx, pid, manual_done=True)).status == OrderStatus.REFUNDED


async def test_refund_unpaid_order_is_rejected(db, settings, notifier, seeded):
    ctx = build_context(settings, db=db, notifier=notifier)
    r = await start_checkout(ctx, WebAppUser(1001, "Budi", "budi", "id"), [("EBOOK", 1)], "IDR")
    from app.errors import InvalidTransition

    with pytest.raises(InvalidTransition):
        await refund_order(ctx, r.order.public_id, manual_done=True)


async def test_stars_provider_contract():
    p = StarsProvider()
    with pytest.raises(PaymentError):
        p.verify_webhook({}, b"")
    with pytest.raises(PaymentError):
        await p.refund(type("P", (), {"event_id": "x"})(), tg_id=1)


async def test_fulfill_requires_sent_delivery(db, settings, notifier, seeded):
    ctx = build_context(settings, db=db, notifier=notifier)
    r = await start_checkout(ctx, WebAppUser(1001, "Budi", "budi", "id"), [("JASA", 1)], "IDR")
    pid = r.order.public_id
    from app.errors import InvalidTransition

    with pytest.raises(InvalidTransition):
        await fulfill_order(ctx, pid)
    await process_confirmed_payment(ctx, provider="mock", event_id="e", order_public_id=pid, amount=r.order.total, currency="IDR")
    assert (await fulfill_order(ctx, pid)).status == OrderStatus.FULFILLED


async def test_run_once_expires_and_delivers(db, settings, notifier, seeded):
    ctx = build_context(settings, db=db, notifier=notifier)
    r = await start_checkout(ctx, WebAppUser(1001, "Budi", "budi", "id"), [("KEY-1", 1)], "IDR")
    from datetime import timedelta
    from sqlalchemy import update
    from app.clock import utcnow

    async with db.begin() as s:
        await s.execute(update(Order).where(Order.public_id == r.order.public_id).values(expires_at=utcnow() - timedelta(minutes=1)))
    assert (await run_once(ctx)) == {"expired": 1, "delivered": 0}


async def test_worker_loop_stops_quickly_and_survives_errors(db, settings, notifier, seeded, monkeypatch):
    ctx = build_context(settings.model_copy(update={"worker_interval_seconds": 1}), db=db, notifier=notifier)
    calls = {"n": 0}

    async def flaky(c):
        calls["n"] += 1
        raise RuntimeError("db hiccup")

    monkeypatch.setattr("app.workers.run_once", flaky)
    stop = asyncio.Event()
    task = asyncio.create_task(worker_loop(ctx, stop))
    await asyncio.sleep(0.2)
    stop.set()
    await asyncio.wait_for(task, timeout=3)
    assert calls["n"] >= 1


def test_check_bearer_edge_cases():
    assert check_bearer("Bearer abc", "abc")
    assert check_bearer("bearer abc", "abc")
    assert not check_bearer("Bearer abc", "")
    assert not check_bearer(None, "abc")
    assert not check_bearer("Bearer", "abc")
    assert not check_bearer("Bearer  abd", "abc")
    assert not check_bearer("Token abc", "abc")
    assert not check_bearer("Bearer abc extra", "abc")


def _init(user, **kw):
    return build_init_data(user, BOT_TOKEN, **kw)


def test_init_data_rejections():
    ok = _init({"id": 5, "first_name": "A"})
    assert verify_init_data(ok, BOT_TOKEN, max_age=60).tg_id == 5
    with pytest.raises(Unauthorized):
        verify_init_data("", BOT_TOKEN, max_age=60)
    with pytest.raises(Unauthorized):
        verify_init_data(ok, "", max_age=60)
    with pytest.raises(Unauthorized):
        verify_init_data(ok.replace("hash=", "h4sh="), BOT_TOKEN, max_age=60)
    with pytest.raises(Unauthorized):
        verify_init_data(ok + "&auth_date=1", BOT_TOKEN, max_age=60)
    with pytest.raises(Unauthorized):
        verify_init_data(_init({"id": 5, "is_bot": True}), BOT_TOKEN, max_age=60)
    with pytest.raises(Unauthorized):
        verify_init_data(_init({"id": -5}), BOT_TOKEN, max_age=60)
    with pytest.raises(Unauthorized):
        verify_init_data(_init({"first_name": "no id"}), BOT_TOKEN, max_age=60)
    with pytest.raises(Unauthorized):
        verify_init_data("x" * 5000, BOT_TOKEN, max_age=60)
    with pytest.raises(Unauthorized):
        verify_init_data(_init({"id": 5}, auth_date=int(time.time()) - 120), BOT_TOKEN, max_age=60)


def test_rate_limiter_window_and_eviction():
    rl = RateLimiter(2, window_seconds=10, max_keys=3)
    rl.check("a", now=0)
    rl.check("a", now=1)
    with pytest.raises(RateLimited) as exc:
        rl.check("a", now=2)
    assert exc.value.details["retry_after"] >= 1
    rl.check("a", now=11)
    for i in range(10):
        rl.check(f"k{i}", now=20 + i * 0.01)
    assert len(rl._hits) <= 11
    rl.check("fresh", now=100)
    assert len(rl._hits) < 11


async def test_signed_provider_refund_is_manual():
    from app.payments.signed import SignedWebhookProvider

    p = SignedWebhookProvider("qris", "s" * 30, 300)
    with pytest.raises(PaymentError) as exc:
        await p.refund(type("P", (), {})())
    assert exc.value.code == "manual_refund"


def test_init_data_with_telegram_signature_field_is_accepted():
    """initData asli Telegram memuat field 'signature'; HMAC dihitung atas semua field selain hash."""
    data = build_init_data({"id": 7, "first_name": "Sari"}, BOT_TOKEN, extra={"signature": "abc_DEF-123", "query_id": "AAH"})
    assert verify_init_data(data, BOT_TOKEN, max_age=60).tg_id == 7


def test_init_data_signature_field_cannot_be_swapped_after_signing():
    data = build_init_data({"id": 7}, BOT_TOKEN, extra={"signature": "original"})
    with pytest.raises(Unauthorized):
        verify_init_data(data.replace("original", "forged"), BOT_TOKEN, max_age=60)
