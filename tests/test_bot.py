from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.bot.common import parse_budget
from app.bot.factory import build_dispatcher, command_list
from app.clock import utcnow
from app.main import build_context
from app.models import Order, ServiceRequest, Ticket, User
from app.services.ai import ingest_document
from app.states import OrderStatus
from tests.botkit import (
    AnswerPreCheckoutQuery,
    FakeSession,
    SendInvoice,
    cb_update,
    make_bot,
    msg_update,
    paid_update,
    precheckout_update,
)
from tests.conftest import make_settings

ADMIN = 999


@pytest_asyncio.fixture
async def rig(db, settings, notifier, seeded):
    ctx = build_context(settings, db=db, notifier=notifier)
    session = FakeSession()
    bot = make_bot(session)
    dp = build_dispatcher(ctx)

    class Rig:
        pass

    r = Rig()
    r.ctx, r.session, r.bot, r.dp, r.notifier = ctx, session, bot, dp, notifier

    async def say(uid, text, name="Budi"):
        await dp.feed_update(bot, msg_update(uid, text, bot, name))

    async def tap(uid, data, name="Budi"):
        await dp.feed_update(bot, cb_update(uid, data, bot, name))

    r.say, r.tap = say, tap
    return r


async def _order_rows(db):
    async with db.session() as s:
        return list((await s.scalars(select(Order).order_by(Order.id))).all())


async def test_start_shows_menu_per_tier(db, notifier, seeded):
    for tier, expect_in, expect_out in [
        ("flagship", {"cat", "orders", "svc:new", "ai:start", "checkin", "top"}, set()),
        ("basic", {"cat", "orders"}, {"svc:new", "ai:start", "checkin"}),
        ("pro", {"cat", "svc:new", "ai:start"}, {"checkin"}),
    ]:
        ctx = build_context(make_settings(tier=tier), db=db, notifier=notifier)
        session = FakeSession()
        bot = make_bot(session)
        dp = build_dispatcher(ctx)
        await dp.feed_update(bot, msg_update(1001, "/start", bot))
        data = set(session.button_data(session.calls[-1]))
        assert expect_in <= data and not (expect_out & data), tier


def test_command_list_follows_features():
    from app.config import Features

    names = {c.command for c in command_list(Features(True, False, False, False, False))}
    assert "katalog" in names and "jasa" not in names and "tanya" not in names


async def test_unknown_command_and_free_text_without_ai(db, notifier, seeded):
    ctx = build_context(make_settings(tier="basic"), db=db, notifier=notifier)
    session, = [FakeSession()]
    bot = make_bot(session)
    dp = build_dispatcher(ctx)
    await dp.feed_update(bot, msg_update(1001, "/nonsense", bot))
    await dp.feed_update(bot, msg_update(1001, "halo apa kabar", bot))
    assert "tidak dikenal" in session.texts()[0] and "Pilih menu" in session.texts()[1]


async def test_banned_user_gets_blocked_message(rig, db):
    async with db.begin() as s:
        await s.execute(update(User).where(User.tg_id == 1001).values(is_banned=True))
    await rig.say(1001, "/start")
    assert "tidak dapat menggunakan layanan" in rig.session.texts()[-1]
    assert rig.session.of(SendInvoice) == []


async def test_catalog_product_and_qty_buttons(rig):
    await rig.tap(1001, "cat")
    await rig.tap(1001, "p:1:1")
    last_edit = [c for c in rig.session.calls if type(c).__name__ == "EditMessageText"]
    assert "Pilih produk" in last_edit[0].text and "Lisensi Pro" in last_edit[1].text
    assert "p:1:2" in str(last_edit[-1].reply_markup) and "buy:1:1:IDR" in str(last_edit[-1].reply_markup)
    await rig.tap(1001, "p:1:99")
    final = [c for c in rig.session.calls if type(c).__name__ == "EditMessageText"][-1]
    assert "Jumlah: 3" in final.text


async def test_buy_with_qris_then_demo_payment_delivers(rig, db, notifier):
    await rig.tap(1001, "buy:1:2:IDR")
    orders = await _order_rows(db)
    assert len(orders) == 1 and orders[0].total == 300_000
    assert orders[0].public_id in rig.session.captions()[0] and "MODE DEMO" in rig.session.captions()[0]
    await rig.tap(1001, f"sim:{orders[0].public_id}")
    assert (await _order_rows(db))[0].status == OrderStatus.FULFILLED
    assert "KEY-AAA" in notifier.messages[0][1] and "KEY-BBB" in notifier.messages[0][1]


async def test_cannot_simulate_or_cancel_other_users_order(rig, db):
    await rig.tap(1001, "buy:2:1:IDR")
    oid = (await _order_rows(db))[0].public_id
    await rig.tap(1002, f"sim:{oid}", name="Sari")
    await rig.tap(1002, f"cx:{oid}", name="Sari")
    assert (await _order_rows(db))[0].status == OrderStatus.PENDING
    assert any("tidak ditemukan" in (a.text or "").lower() for a in rig.session.answers())


async def test_cancel_own_order_and_double_cancel(rig, db):
    await rig.tap(1001, "buy:1:1:IDR")
    oid = (await _order_rows(db))[0].public_id
    await rig.tap(1001, f"cx:{oid}")
    assert (await _order_rows(db))[0].status == OrderStatus.CANCELLED
    await rig.tap(1001, f"cx:{oid}")
    assert any("tidak bisa menjadi" in (a.text or "").lower() for a in rig.session.answers())


@pytest.mark.parametrize("data", ["buy:abc:1:IDR", "buy:1:1", "p:1", "buy:1:1:IDR:extra", "st:", "buy:99999999999:1:IDR"])
async def test_tampered_callback_data_is_rejected_gracefully(rig, db, data):
    await rig.tap(1001, data)
    assert await _order_rows(db) == []
    assert rig.session.answers()


async def test_out_of_stock_buy_shows_error_and_creates_nothing(rig, db):
    await rig.tap(1001, "buy:1:3:IDR")
    await rig.tap(1002, "buy:1:1:IDR", name="Sari")
    assert len(await _order_rows(db)) == 1
    assert any("stok" in (a.text or "").lower() for a in rig.session.answers())


async def test_stars_flow_invoice_prechecks_and_payment(rig, db, notifier):
    await rig.tap(1001, "buy:2:1:XTR")
    invoice = rig.session.of(SendInvoice)[0]
    assert invoice.currency == "XTR" and invoice.prices[0].amount == 40 and invoice.payload.startswith("ETH-")
    pid = invoice.payload
    await rig.dp.feed_update(rig.bot, precheckout_update(1002, pid, 40, rig.bot))
    await rig.dp.feed_update(rig.bot, precheckout_update(1001, pid, 41, rig.bot))
    await rig.dp.feed_update(rig.bot, precheckout_update(1001, pid, 40, rig.bot, currency="IDR"))
    await rig.dp.feed_update(rig.bot, precheckout_update(1001, "ETH-NOPE0000", 40, rig.bot))
    await rig.dp.feed_update(rig.bot, precheckout_update(1001, pid, 40, rig.bot))
    results = [c.ok for c in rig.session.of(AnswerPreCheckoutQuery)]
    assert results == [False, False, False, False, True]
    await rig.dp.feed_update(rig.bot, paid_update(1001, pid, 40, "charge-1", rig.bot))
    await rig.dp.feed_update(rig.bot, paid_update(1001, pid, 40, "charge-1", rig.bot))
    assert (await _order_rows(db))[0].status == OrderStatus.FULFILLED
    assert len(notifier.messages) == 1 and "https://example.com/ebook" in notifier.messages[0][1]


async def test_stars_precheckout_rejects_expired_order(rig, db):
    await rig.tap(1001, "buy:2:1:XTR")
    pid = (await _order_rows(db))[0].public_id
    async with db.begin() as s:
        await s.execute(update(Order).values(expires_at=utcnow() - timedelta(minutes=1)))
    await rig.dp.feed_update(rig.bot, precheckout_update(1001, pid, 40, rig.bot))
    assert [c.ok for c in rig.session.of(AnswerPreCheckoutQuery)] == [False]


async def test_stars_payment_wrong_amount_goes_to_review_and_alerts(rig, db, notifier):
    await rig.tap(1001, "buy:2:1:XTR")
    pid = (await _order_rows(db))[0].public_id
    await rig.dp.feed_update(rig.bot, paid_update(1001, pid, 30, "charge-bad", rig.bot))
    assert (await _order_rows(db))[0].status == OrderStatus.NEEDS_REVIEW
    assert notifier.alerts
    assert len(notifier.messages) == 1 and "ditinjau admin" in notifier.messages[0][1]


async def test_orders_list_and_detail(rig, db):
    await rig.say(1001, "/pesanan")
    assert "Belum ada pesanan" in rig.session.texts()[-1]
    await rig.tap(1001, "buy:2:1:IDR")
    await rig.say(1001, "/pesanan")
    oid = (await _order_rows(db))[0].public_id
    assert f"o:{oid}" in rig.session.button_data(rig.session.calls[-1])
    await rig.tap(1001, f"o:{oid}")
    edits = [c for c in rig.session.calls if type(c).__name__ == "EditMessageText"]
    assert oid in edits[-1].text and "menunggu pembayaran" in edits[-1].text


async def test_service_form_full_flow_with_validation_retries(rig, db, notifier):
    await rig.tap(1001, "svc:new")
    await rig.tap(1001, "svc:cat:setup_bot")
    await rig.say(1001, "ab")
    assert "Judul 3-120" in rig.session.texts()[-1]
    await rig.say(1001, "Bot toko e-book")
    await rig.say(1001, "pendek")
    assert "Detail 10-2000" in rig.session.texts()[-1]
    await rig.say(1001, "Saya perlu bot untuk menjual e-book dengan QRIS dan dashboard.")
    await rig.say(1001, "gratis aja")
    assert "tidak terbaca" in rig.session.texts()[-1]
    await rig.say(1001, "1,5jt")
    await rig.say(1001, "@budi")
    assert "Periksa permintaan" in rig.session.texts()[-1] and "Rp1.500.000" in rig.session.texts()[-1]
    await rig.tap(1001, "svc:send")
    async with db.session() as s:
        req = await s.scalar(select(ServiceRequest))
    assert req.budget_idr == 1_500_000 and req.title == "Bot toko e-book" and req.contact == "@budi"
    assert any(req.public_id in a for a in notifier.alerts)


async def test_service_form_cancel_and_wrong_input_type(rig, db):
    await rig.say(1001, "/jasa")
    await rig.tap(1001, "svc:cat:mini_app")
    await rig.say(1001, "/batal")
    assert "Dibatalkan" in rig.session.texts()[-1]
    await rig.say(1001, "teks acak")
    async with db.session() as s:
        assert (await s.scalar(select(ServiceRequest))) is None


async def test_service_confirm_cannot_be_replayed_after_completion(rig, db):
    await rig.tap(1001, "svc:new")
    await rig.tap(1001, "svc:cat:lainnya")
    await rig.say(1001, "Judul layanan")
    await rig.say(1001, "Detail kebutuhan layanan saya cukup panjang.")
    await rig.say(1001, "lewati")
    await rig.say(1001, "budi@example.com")
    await rig.tap(1001, "svc:send")
    await rig.tap(1001, "svc:send")
    async with db.session() as s:
        assert len((await s.scalars(select(ServiceRequest))).all()) == 1


@pytest.mark.parametrize(
    "text,expected",
    [("1500000", 1_500_000), ("1.500.000", 1_500_000), ("Rp 1.500.000", 1_500_000), ("1,5jt", 1_500_000), ("2 juta", 2_000_000),
     ("750rb", 750_000), ("750 ribu", 750_000), ("abc", None), ("", None), ("-5", None), ("1e9", None), ("12345678901234", None)],
)
def test_parse_budget(text, expected):
    assert parse_budget(text) == expected


KB = "Jam operasional kami Senin sampai Jumat pukul 09.00 sampai 17.00 WIB.\n\nProduk dikirim otomatis setelah pembayaran QRIS terkonfirmasi."


async def test_ai_command_known_and_unknown_question(rig, db, notifier):
    async with db.begin() as s:
        await ingest_document(s, "FAQ", KB)
    await rig.say(1001, "/tanya")
    await rig.say(1001, "Jam operasional toko kapan?")
    assert "09.00" in rig.session.texts()[-1]
    await rig.say(1001, "Apakah ada cabang di Surabaya timur?")
    assert "teruskan ke admin" in rig.session.texts()[-1]
    assert any("/jawab" in a for a in notifier.alerts)
    async with db.session() as s:
        assert len((await s.scalars(select(Ticket))).all()) == 1


async def test_free_text_goes_to_ai_when_enabled_and_commands_inside_ai_mode_still_work(rig, db):
    async with db.begin() as s:
        await ingest_document(s, "FAQ", KB)
    await rig.say(1001, "kapan jam operasional toko")
    assert "09.00" in rig.session.texts()[-1]
    await rig.say(1001, "/tanya")
    await rig.say(1001, "/menu")
    assert "Selamat datang" in rig.session.texts()[-1]
    await rig.say(1001, "kapan jam operasional toko")
    assert "09.00" in rig.session.texts()[-1]


async def test_loyalty_commands(rig):
    await rig.say(1001, "/checkin")
    await rig.say(1001, "/checkin")
    await rig.say(1001, "/poin")
    await rig.say(1002, "/top", name="Sari")
    texts = rig.session.texts()
    assert "+10 poin" in texts[0] and "sudah check-in" in texts[1] and "Poin Anda: 10" in texts[2] and "Budi - 10" in texts[3]


async def test_admin_commands_gated_to_admins(rig, db, notifier):
    await rig.tap(1001, "buy:2:1:IDR")
    oid = (await _order_rows(db))[0].public_id
    await rig.say(1001, f"/order {oid}")
    assert "tidak dikenal" in rig.session.texts(1001)[-1]
    await rig.say(ADMIN, "/stats", name="Admin")
    assert "Ringkasan pesanan" in rig.session.texts(ADMIN)[-1]
    await rig.say(ADMIN, f"/order {oid}", name="Admin")
    assert oid in rig.session.texts(ADMIN)[-1] and "menunggu pembayaran" in rig.session.texts(ADMIN)[-1]
    await rig.say(ADMIN, "/order", name="Admin")
    assert "Format" in rig.session.texts(ADMIN)[-1]
    await rig.say(ADMIN, "/order ETH-NOPE0000", name="Admin")
    assert "tidak ditemukan" in rig.session.texts(ADMIN)[-1]


async def test_admin_review_approve_refund_and_ban(rig, db, notifier):
    await rig.tap(1001, "buy:1:1:IDR")
    oid = (await _order_rows(db))[0].public_id
    from app.services.payment_flow import process_confirmed_payment

    await process_confirmed_payment(rig.ctx, provider="mock", event_id="over", order_public_id=oid, amount=150_500, currency="IDR")
    await rig.say(ADMIN, f"/approve {oid}", name="Admin")
    assert (await _order_rows(db))[0].status == OrderStatus.FULFILLED and len(notifier.messages) == 2
    await rig.say(ADMIN, f"/refund {oid}", name="Admin")
    assert "refund manual" in rig.session.texts(ADMIN)[-1].lower()
    await rig.say(ADMIN, f"/refund {oid} manual", name="Admin")
    assert (await _order_rows(db))[0].status == OrderStatus.REFUNDED
    await rig.say(ADMIN, "/ban 1001", name="Admin")
    await rig.say(1001, "/start")
    assert "tidak dapat menggunakan layanan" in rig.session.texts(1001)[-1]
    await rig.say(ADMIN, "/unban 1001", name="Admin")
    await rig.say(ADMIN, "/ban abc", name="Admin")
    assert "harus angka" in rig.session.texts(ADMIN)[-1]


async def test_admin_answers_ticket_via_bot(rig, db, notifier):
    await rig.say(1001, "/tanya")
    await rig.say(1001, "Pertanyaan yang belum ada jawabannya")
    async with db.session() as s:
        tid = (await s.scalar(select(Ticket))).id
    await rig.say(ADMIN, f"/jawab {tid} Silakan hubungi kami di jam kerja.", name="Admin")
    assert "terkirim" in rig.session.texts(ADMIN)[-1] and "hubungi kami" in notifier.messages[-1][1]
    await rig.say(ADMIN, f"/jawab {tid} lagi", name="Admin")
    assert "sudah dijawab" in rig.session.texts(ADMIN)[-1].lower()
    await rig.say(ADMIN, "/jawab x", name="Admin")
    assert "Format" in rig.session.texts(ADMIN)[-1]


async def test_bot_rate_limit_message(rig):
    rig.ctx.limiter.limit = 3
    for _ in range(6):
        await rig.say(1001, "/help")
    assert any("Pelan-pelan" in t for t in rig.session.texts())
    before = len(rig.session.texts(1002))
    await rig.say(1002, "/help", name="Sari")
    assert len(rig.session.texts(1002)) == before + 1


async def test_unexpected_error_is_hidden_from_user(rig, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("detail internal rahasia")

    monkeypatch.setattr("app.bot.handlers.shop.catalog_view", boom)
    await rig.say(1001, "/katalog")
    assert "rahasia" not in " ".join(rig.session.texts())
    await rig.tap(1001, "cat")
    assert any("Terjadi kesalahan" in (a.text or "") for a in rig.session.answers())


async def test_hapusdata_flow_in_bot(rig, db):
    await rig.say(1001, "/hapusdata")
    assert "tidak bisa dikembalikan" in rig.session.texts()[-1]
    await rig.tap(1001, "pdp:yes")
    async with db.session() as s:
        assert (await s.scalar(select(User).where(User.id == 1))).first_name == "Pengguna terhapus"
    await rig.tap(1002, "buy:2:1:IDR", name="Sari")
    await rig.tap(1002, "pdp:yes", name="Sari")
    assert any("pesanan yang belum selesai" in (a.text or "").lower() for a in rig.session.answers())
