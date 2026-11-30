from sqlalchemy import select

from app.models import Product, User
from app.services.ai import answer_question
from tests.test_api import ADMIN, client, ctx  # noqa: F401


async def _ask(db, settings, tg_id, question):
    async with db.begin() as s:
        user = (await s.scalars(select(User).where(User.tg_id == tg_id))).one()
        return await answer_question(s, settings, user, question)


async def test_assistant_answers_product_questions_without_any_faq(db, settings, seeded):
    ans = await _ask(db, settings, 1001, "berapa harga e-book jualan")
    assert ans.handoff is False
    assert "E-book Jualan" in ans.text and "Rp50.000" in ans.text and ans.source == "Katalog produk"


async def test_inactive_products_are_not_quoted(db, settings, seeded):
    async with db.begin() as s:
        p = (await s.scalars(select(Product).where(Product.sku == "EBOOK"))).one()
        p.is_active = False
    ans = await _ask(db, settings, 1001, "berapa harga e-book jualan")
    assert ans.handoff is True and ans.ticket_id


async def test_unrelated_question_still_goes_to_admin(db, settings, seeded):
    ans = await _ask(db, settings, 1001, "kapan kiamat terjadi menurut ramalan")
    assert ans.handoff is True and ans.ticket_id


async def test_ai_status_explains_empty_knowledge_base(client):
    r = await client.get("/api/v1/admin/ai/status", headers=ADMIN)
    d = r.json()["data"]
    assert d["feature"] is True and d["provider"] == "extractive" and d["llm_ready"] is False
    assert d["docs"] == 0 and d["products"] >= 1 and d["keys"]["groq"] is False

    await client.post("/api/v1/admin/knowledge", headers=ADMIN, json={"title": "FAQ Jam", "content": "Admin membalas Senin sampai Jumat pukul 09.00 sampai 17.00 WIB."})
    d = (await client.get("/api/v1/admin/ai/status", headers=ADMIN)).json()["data"]
    assert d["docs"] == 1 and d["chunks"] >= 1


async def test_ai_status_requires_admin(client):
    assert (await client.get("/api/v1/admin/ai/status")).status_code == 401


async def test_list_questions_get_the_full_catalog(db, settings, seeded):
    for q in ["apa saja produk yang ada bro", "ada apa aja di sini", "daftar produk dong", "katalognya apa", "jual apa aja kak", "produk apa yang tersedia"]:
        ans = await _ask(db, settings, 1001, q)
        assert ans.handoff is False and ans.ticket_id is None, q
        assert "Produk yang tersedia:" in ans.text and "E-book Jualan" in ans.text and "Rp50.000" in ans.text, q
        assert "Lisensi Pro" in ans.text and "Setup Bot" in ans.text, q


async def test_catalog_listing_skips_inactive_and_specific_questions_still_match_one_product(db, settings, seeded):
    async with db.begin() as s:
        (await s.scalars(select(Product).where(Product.sku == "TPL"))).one().is_active = False
    listing = await _ask(db, settings, 1001, "apa saja produk yang ada bro")
    assert "Template" not in listing.text
    one = await _ask(db, settings, 1001, "berapa harga e-book jualan")
    assert "Produk yang tersedia:" not in one.text and "Rp50.000" in one.text


async def test_non_catalog_questions_do_not_trigger_listing():
    from app.services.ai import is_catalog_question

    assert not is_catalog_question("bagaimana cara refund pesanan saya")
    assert not is_catalog_question("jam berapa admin membalas")
    assert not is_catalog_question("apa saja syarat refund")
    assert not is_catalog_question("Pertanyaan pribadi saya tentang apa saja")
    assert not is_catalog_question("cara daftar akun bagaimana")
    assert is_catalog_question("Apa saja produk yang ada bro")


async def test_listing_and_answers_include_live_stock(db, settings, seeded):
    listing = await _ask(db, settings, 1001, "apa saja produk yang ada bro")
    assert "Lisensi Pro (Rp150.000 atau 100 Stars, stok 3)" in listing.text

    one = await _ask(db, settings, 1001, "stok lisensi pro masih ada berapa")
    assert "Stok: tersedia 3 unit" in one.text

    from app.services.catalog import add_stock  # noqa: F401  (stok habis dicek lewat pesanan di bawah)
    from app.services.orders import ItemRequest, create_order

    async with db.begin() as s:
        user = (await s.scalars(select(User).where(User.tg_id == 1001))).one()
        await create_order(s, settings, user, [ItemRequest(seeded["key"], 3)], "IDR")  # 3 kunci dipesan
    soldout = await _ask(db, settings, 1002, "stok lisensi pro masih ada berapa")
    assert "Stok: habis" in soldout.text


class _SpyLLM:
    def __init__(self, reply="Jawaban model."):
        self.reply, self.prompts = reply, []

    async def complete(self, system, user, max_tokens):
        self.prompts.append(user)
        return self.reply


async def test_model_receives_fresh_product_data_only_for_product_questions(db, settings, seeded):
    spy = _SpyLLM()
    async with db.begin() as s:
        user = (await s.scalars(select(User).where(User.tg_id == 1001))).one()
        ans = await answer_question(s, settings, user, "berapa harga template", llm=spy)
    assert ans.text == "Jawaban model." and "DATA PRODUK TERKINI" in spy.prompts[0]
    assert "Template (Rp75.000)" in spy.prompts[0] and "Lisensi Pro (Rp150.000 atau 100 Stars, stok 3)" in spy.prompts[0]
    assert "harga dan stok hanya boleh diambil dari sini" in spy.prompts[0]

    async with db.begin() as s:
        ingest = __import__("app.services.ai", fromlist=["ingest_document"]).ingest_document
        await ingest(s, "FAQ Jam", "Admin membalas Senin sampai Jumat pukul 09.00 sampai 17.00 WIB setiap minggu.")
    spy2 = _SpyLLM()
    async with db.begin() as s:
        user = (await s.scalars(select(User).where(User.tg_id == 1001))).one()
        await answer_question(s, settings, user, "jam admin membalas pukul berapa", llm=spy2)
    assert spy2.prompts and "DATA PRODUK TERKINI" not in spy2.prompts[0]
