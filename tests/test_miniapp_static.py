import re
from pathlib import Path

import httpx
import pytest
from asgi_lifespan import LifespanManager

from app.main import STATIC_DIR, build_context, create_app
from tests.test_api import ADMIN, client, ctx, make_order, tma  # noqa: F401
from tests.conftest import make_settings

STATIC = Path(STATIC_DIR)


async def test_static_files_served_with_csp(client):
    page = await client.get("/miniapp/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    csp = page.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "frame-ancestors https://web.telegram.org" in csp and "unsafe-inline" not in csp
    js = await client.get("/miniapp/app.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert (await client.get("/miniapp/style.css")).status_code == 200


async def test_api_routes_keep_deny_framing_and_no_store(client):
    r = await client.get("/health")
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"


def test_static_html_is_csp_compliant():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), "script inline terdeteksi"
    assert "style=" not in html and "<style" not in html and "onclick=" not in html
    scripts = re.findall(r'<script[^>]*src="([^"]+)"', html)
    assert set(scripts) <= {"app.js", "https://telegram.org/js/telegram-web-app.js"}


def test_js_never_uses_innerhtml_or_eval():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert banned not in js, banned


def test_css_has_no_external_imports_or_inline_data_needed():
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert "@import" not in css and "url(http" not in css


def test_font_is_bundled_locally_and_referenced_by_css():
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "fonts.googleapis.com" not in css + html and "fonts.gstatic.com" not in css + html
    assert "cdn.tailwindcss.com" not in html
    font = STATIC / "fonts" / "Inter-latin-wght.woff2"
    assert font.exists() and font.read_bytes()[:4] == b"wOF2"
    assert "fonts/Inter-latin-wght.woff2" in css


def test_js_never_sets_inline_style_markup():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'setAttribute("style"' not in js and "cssText" not in js and ".style =" not in js


def test_every_element_id_used_by_js_exists_in_html():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    ids = set(re.findall(r'\$\("([a-z0-9-]+)"\)', js))
    missing = {i for i in ids if f'id="{i}"' not in html}
    assert not missing, f"id tidak ada di index.html: {missing}"


def test_both_themes_define_the_same_tokens():
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    light = set(re.findall(r"(--[a-z0-9-]+):", css.split("[data-theme=\"dark\"]")[0]))
    dark = set(re.findall(r"(--[a-z0-9-]+):", css.split("[data-theme=\"dark\"]")[1].split("* { box-sizing")[0]))
    assert dark <= light, f"token gelap tanpa padanan terang: {dark - light}"
    assert {"--canvas", "--card", "--text", "--muted", "--orange"} <= dark


async def test_font_file_is_served(client):
    r = await client.get("/miniapp/fonts/Inter-latin-wght.woff2")
    assert r.status_code == 200 and r.content[:4] == b"wOF2"


class FakeBot:
    def __init__(self):
        self.calls = []

    async def create_invoice_link(self, **kw):
        self.calls.append(kw)
        return "https://t.me/$invoice-abc"


async def test_invoice_link_for_stars_order(db, notifier, settings, seeded):
    ctx_ = build_context(settings, db=db, notifier=notifier, bot=FakeBot())
    app = create_app(settings, ctx=ctx_, run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://t") as c:
            order = (await make_order(c, [("EBOOK", 1)], currency="XTR")).json()["data"]
            r = await c.post(f"/api/v1/miniapp/orders/{order['id']}/invoice-link", headers=tma())
            assert r.status_code == 200 and r.json()["data"]["url"].startswith("https://t.me/")
            call = ctx_.bot.calls[0]
            assert call["currency"] == "XTR" and call["prices"][0].amount == 40 and call["payload"] == order["id"]
            other = await c.post(f"/api/v1/miniapp/orders/{order['id']}/invoice-link", headers=tma(1002, "Sari"))
            assert other.status_code == 404
            idr = (await make_order(c, [("EBOOK", 1)], currency="IDR")).json()["data"]
            assert (await c.post(f"/api/v1/miniapp/orders/{idr['id']}/invoice-link", headers=tma())).status_code == 404


async def test_invoice_link_without_bot_is_404(client):
    order = (await make_order(client, [("EBOOK", 1)], currency="XTR")).json()["data"]
    assert (await client.post(f"/api/v1/miniapp/orders/{order['id']}/invoice-link", headers=tma())).status_code == 404


async def test_seed_is_idempotent(tmp_path):
    from sqlalchemy import func, select

    from app.db import Database
    from app.models import KnowledgeDoc, Product, StockItem
    from scripts.seed import CATALOG, run

    s = make_settings(tmp_path)
    db = Database(s.database_url)
    await db.drop_all()
    await run(s)
    await run(s)
    async with db.session() as sess:
        assert await sess.scalar(select(func.count(Product.id))) == len(CATALOG)
        assert await sess.scalar(select(func.count(StockItem.id))) == 15
        assert await sess.scalar(select(func.count(KnowledgeDoc.id))) == 1
    await db.drop_all()
    await db.dispose()


async def test_pending_order_detail_includes_payment_info_but_paid_does_not(client):
    from tests.test_api import ADMIN

    order = (await make_order(client, [("EBOOK", 1)])).json()["data"]
    detail = (await client.get(f"/api/v1/miniapp/orders/{order['id']}", headers=tma())).json()["data"]
    assert detail["payment"]["has_qr"] is True and detail["payment"]["amount"] == 50_000
    await client.post("/api/v1/admin/dev/simulate-payment", json={"order_id": order["id"]}, headers=ADMIN)
    paid = (await client.get(f"/api/v1/miniapp/orders/{order['id']}", headers=tma())).json()["data"]
    assert "payment" not in paid and paid["status"] == "fulfilled"
