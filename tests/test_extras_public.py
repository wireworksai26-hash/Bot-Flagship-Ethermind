"""Sampul produk, formulir jasa di mini app, dan landing page."""
import re
from pathlib import Path

import httpx
from asgi_lifespan import LifespanManager

from app.covers import GLYPHS, render_cover
from app.main import LANDING_DIR, build_context, create_app
from tests.conftest import make_settings
from tests.test_api import ADMIN, client, ctx, tma  # noqa: F401

SVC = "/api/v1/miniapp/service-requests"
VALID = {"category": "setup_bot", "title": "Bot toko e-book", "details": "Butuh bot jualan e-book dengan QRIS dan kirim otomatis.", "budget_idr": 1_500_000, "contact": "@budi"}


# ---- Sampul produk ----
def test_cover_is_deterministic_and_contains_no_text():
    a, b = render_cover("EBOOK", "link"), render_cover("EBOOK", "link")
    assert a == b and a.startswith("<svg") and "<text" not in a and "<script" not in a
    assert render_cover("EBOOK", "link") != render_cover("EBOOK", "key")
    assert set(GLYPHS) == {"key", "link", "file", "manual"}
    assert "<svg" in render_cover("X1", "tidak-dikenal")


async def test_cover_served_with_cache_and_svg_type(client):
    r = await client.get("/covers/EBOOK.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert "max-age=3600" in r.headers["cache-control"] and "default-src 'none'" in r.headers["content-security-policy"]


async def test_cover_rejects_unknown_malformed_and_inactive_products(client):
    assert (await client.get("/covers/NOPE-1.svg")).status_code == 404
    assert (await client.get("/covers/a.svg")).status_code == 404  # terlalu pendek
    assert (await client.get("/covers/..%2Fetc.svg")).status_code == 404
    body = {"sku": "EBOOK", "name": "E-book Jualan", "price_idr": 50_000, "kind": "link", "payload": "https://example.com/e", "is_active": False}
    assert (await client.post("/api/v1/admin/products", json=body, headers=ADMIN)).status_code in (200, 201)
    assert (await client.get("/covers/EBOOK.svg")).status_code == 404


async def test_products_expose_cover_url(client):
    r = await client.get("/api/v1/miniapp/products", headers=tma())
    assert r.status_code == 200
    assert all(p["cover_url"] == f"/covers/{p['sku']}.svg" for p in r.json()["data"])


# ---- Formulir jasa di mini app ----
async def test_miniapp_creates_service_request_and_alerts_admin(client, notifier):
    r = await client.post(SVC, json=VALID, headers=tma())
    assert r.status_code == 201
    data = r.json()["data"]
    assert data["id"].startswith("JASA-") and data["status"] == "new" and data["category_label"] == "Setup bot toko"
    assert any(data["id"] in a for a in notifier.alerts)
    mine = (await client.get(SVC, headers=tma())).json()["data"]
    assert [m["id"] for m in mine] == [data["id"]]
    assert (await client.get(SVC, headers=tma(tg_id=1002, name="Sari"))).json()["data"] == []


async def test_me_lists_service_categories(client):
    me = (await client.get("/api/v1/miniapp/me", headers=tma())).json()["data"]
    assert "setup_bot" in me["service_categories"] and "service_orders" in me["features"]


async def test_service_request_validation(client):
    bad = [
        {**VALID, "category": "hack"},
        {**VALID, "title": "ab"},
        {**VALID, "details": "pendek"},
        {**VALID, "budget_idr": 0},
        {**VALID, "budget_idr": -5},
        {**VALID, "budget_idr": "1500000"},
        {**VALID, "budget_idr": 1.5},
        {**VALID, "contact": "  "},
        {**VALID, "contact": "!!"},
        {**VALID, "extra": "x"},
        {k: v for k, v in VALID.items() if k != "title"},
    ]
    for body in bad:
        r = await client.post(SVC, json=body, headers=tma())
        assert r.status_code in (400, 422), (body, r.status_code, r.text)
    assert (await client.get(SVC, headers=tma())).json()["data"] == []


async def test_service_request_requires_valid_identity_and_allows_no_budget(client):
    assert (await client.post(SVC, json=VALID)).status_code == 401
    assert (await client.post(SVC, json=VALID, headers={"Authorization": "tma garbage"})).status_code == 401
    ok = await client.post(SVC, json={**VALID, "budget_idr": None}, headers=tma())
    assert ok.status_code == 201 and ok.json()["data"]["budget_idr"] is None


async def test_service_request_survives_admin_alert_failure(client, notifier):
    async def boom(text):
        raise RuntimeError("telegram down")

    notifier.alert_admins = boom
    r = await client.post(SVC, json=VALID, headers=tma())
    assert r.status_code == 201
    assert len((await client.get(SVC, headers=tma())).json()["data"]) == 1


async def test_banned_user_cannot_create_request(client):
    assert (await client.post("/api/v1/admin/users/1001/ban", json={"banned": True}, headers=ADMIN)).status_code in (200, 204)
    r = await client.post(SVC, json=VALID, headers=tma())
    assert r.status_code == 403


async def test_service_feature_off_hides_endpoint(db, tmp_path, notifier, seeded):
    s = make_settings(tmp_path, feature_service_orders=False)
    ctx = build_context(s, db=db, notifier=notifier)
    app = create_app(s, ctx=ctx, run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://test") as c:
            assert (await c.post(SVC, json=VALID, headers=tma())).status_code == 404
            assert (await c.get("/api/v1/miniapp/me", headers=tma())).json()["data"]["service_categories"] is None


# ---- Landing page ----
async def test_landing_served_with_strict_csp_and_fallback_cta(client):
    r = await client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp
    assert "{{BOT_URL}}" not in r.text and 'href="#paket"' in r.text
    assert "Rp1.500.000" in r.text and "Rp2.900.000" in r.text and "Rp4.500.000" in r.text
    assert (await client.get("/site/landing.css")).status_code == 200
    assert (await client.get("/site/theme.js")).status_code == 200 and 'id="theme-toggle"' in r.text
    assert (await client.get("/site/fonts/Inter-latin-wght.woff2")).status_code == 200


async def _landing_with(db, tmp_path, notifier, username):
    s = make_settings(tmp_path, public_bot_username=username)
    app = create_app(s, ctx=build_context(s, db=db, notifier=notifier), run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://test") as c:
            return (await c.get("/")).text


async def test_landing_bot_url_uses_only_valid_usernames(db, tmp_path, notifier, seeded):
    assert 'href="https://t.me/ethermind_bot"' in await _landing_with(db, tmp_path, notifier, "@ethermind_bot")
    for evil in ('x"><script>alert(1)</script>', "a b", "ab", "javascript:alert(1)"):
        html = await _landing_with(db, tmp_path, notifier, evil)
        assert "<script>alert" not in html and "t.me/" not in html.split("<body>")[1] and 'href="#paket"' in html


async def test_landing_can_be_disabled(db, tmp_path, notifier, seeded):
    s = make_settings(tmp_path, landing_page=False)
    app = create_app(s, ctx=build_context(s, db=db, notifier=notifier), run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://test") as c:
            assert (await c.get("/")).status_code == 404


def test_landing_html_is_csp_clean_and_has_no_invented_claims():
    html = (Path(LANDING_DIR) / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script[^>]*>", html)
    assert all('src="/site/' in s for s in scripts) and "<style" not in html and not re.search(r"\sstyle=|\son[a-z]+=", html)
    assert "</script>" not in html.replace('<script src="/site/theme.js"></script>', "")
    assert not re.search(r"https?://(?!www\.w3\.org|t\.me)", html.replace("{{BOT_URL}}", ""))
    for fake in ("testimoni dari", "ribuan klien", "terjual", "★", "hitung mundur"):
        assert fake not in html.lower().replace("testimoni jujur", "")
    assert "Khusus Telegram" in html and "31 Desember 2026" in html
