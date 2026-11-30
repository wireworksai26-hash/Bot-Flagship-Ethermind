import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.bot.factory import build_dispatcher
from app.main import build_context
from app.models import Ticket
from tests.botkit import FakeSession, SendMessage, cb_update, make_bot, msg_update
from tests.conftest import make_settings


async def _make_rig(db, notifier, settings_kw):
    ctx = build_context(make_settings(**settings_kw), db=db, notifier=notifier)
    session = FakeSession()
    bot = make_bot(session)
    dp = build_dispatcher(ctx)

    class Rig:
        pass

    r = Rig()
    r.ctx, r.session, r.notifier = ctx, session, notifier

    async def say(uid, text, name="Budi"):
        await dp.feed_update(bot, msg_update(uid, text, bot, name))

    async def tap(uid, data, name="Budi"):
        await dp.feed_update(bot, cb_update(uid, data, bot, name))

    r.say, r.tap = say, tap
    return r


@pytest_asyncio.fixture
async def rig(db, notifier, settings, seeded):
    return await _make_rig(db, notifier, dict(database_url=settings.database_url, public_base_url="https://shop.example.com"))


def _last_markup(rig):
    return [c for c in rig.session.of(SendMessage)][-1].reply_markup


def _buttons(markup):
    return [(b.text, b.callback_data, b.web_app.url if b.web_app else None) for row in markup.inline_keyboard for b in row] if markup else []


async def _tickets(db):
    async with db.session() as s:
        return await s.scalar(select(func.count(Ticket.id)))


async def test_plain_text_reaches_assistant_without_tanya_command(rig, db):
    await rig.say(1001, "apa saja produk yang ada bro")
    text = rig.session.texts()[-1]
    assert "Produk yang tersedia:" in text and "Rp50.000" in text
    assert await _tickets(db) == 0


async def test_greeting_gets_friendly_reply_with_menu_buttons_and_no_ticket(rig, db):
    await rig.say(1001, "halo kak")
    assert "asisten Ethermind" in rig.session.texts()[-1]
    labels = [b[0] for b in _buttons(_last_markup(rig))]
    assert {"🚀 Buka Mini App", "🛍️ Katalog produk", "📦 Pesanan saya"} <= set(labels)
    assert await _tickets(db) == 0


async def test_mini_app_button_opens_the_miniapp_url(rig):
    await rig.say(1001, "halo")
    web = [b for b in _buttons(_last_markup(rig)) if b[2]]
    assert web == [("🚀 Buka Mini App", None, "https://shop.example.com/miniapp/")]


async def test_thanks_and_orders_intents_do_not_open_tickets(rig, db):
    await rig.say(1001, "makasih ya")
    assert "Sama-sama" in rig.session.texts()[-1]
    await rig.say(1001, "cek pesanan saya dong")
    assert "Pesanan saya" in rig.session.texts()[-1]
    assert ("📦 Pesanan saya", "orders", None) in _buttons(_last_markup(rig))
    assert await _tickets(db) == 0


async def test_product_question_offers_a_button_to_that_product(rig, seeded):
    await rig.say(1001, "berapa harga e-book jualan")
    buttons = _buttons(_last_markup(rig))
    assert ("🔍 Lihat E-book Jualan", f"p:{seeded['link']}:1", None) in buttons


async def test_catalog_answer_has_a_button_per_product_that_opens_it(rig, db, seeded):
    await rig.say(1001, "daftar produk dong")
    buttons = _buttons(_last_markup(rig))
    product_buttons = [b for b in buttons if b[1] and b[1].startswith("p:")]
    assert len(product_buttons) == 4 and any(b[0] == "🔍 Lihat Lisensi Pro" for b in product_buttons)
    await rig.tap(1001, product_buttons[0][1])  # tombol produk membuka detail produk di bot
    assert any("Pilih produk" in (getattr(c, "text", "") or "") or "Lisensi" in (getattr(c, "text", "") or "") for c in rig.session.calls)


async def test_miniapp_button_is_omitted_without_https_base_url(db, notifier, settings, seeded):
    rig2 = await _make_rig(db, notifier, dict(database_url=settings.database_url, public_base_url=""))
    await rig2.say(1001, "halo")
    web = [b for b in _buttons(_last_markup(rig2)) if b[2]]
    assert web == [] and any(b[0] == "🛍️ Katalog produk" for b in _buttons(_last_markup(rig2)))


async def test_shop_buttons_are_omitted_when_shop_is_disabled(db, notifier, settings, seeded):
    rig3 = await _make_rig(db, notifier, dict(database_url=settings.database_url, tier="custom", feature_ai=True, feature_shop=False))
    await rig3.say(1001, "halo")
    labels = [b[0] for b in _buttons(_last_markup(rig3))]
    assert "🛍️ Katalog produk" not in labels and "📦 Pesanan saya" not in labels


async def test_unrelated_question_still_hands_off_to_admin(rig, db):
    await rig.say(1001, "kapan kiamat terjadi menurut ramalan")
    assert "teruskan ke admin" in rig.session.texts()[-1]
    assert await _tickets(db) == 1


async def test_faq_question_is_not_mistaken_for_menu(rig, db):
    from app.services.ai import ingest_document

    async with db.begin() as s:
        await ingest_document(s, "FAQ", "Jam operasional: tim kami membalas Senin sampai Jumat pukul 09.00 sampai 17.00 WIB di toko kami.")
    await rig.say(1001, "kapan jam operasional toko")
    assert "09.00" in rig.session.texts()[-1]


async def test_welcome_text_mentions_free_chat(rig):
    await rig.say(1001, "/start")
    assert "langsung mengetik" in rig.session.texts()[-1]
