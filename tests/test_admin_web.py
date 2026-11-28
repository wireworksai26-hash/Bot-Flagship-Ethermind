import time

import httpx
import pytest
from asgi_lifespan import LifespanManager

from app.api.admin_session import SESSION_COOKIE, make_session, read_session
from app.main import build_context, create_app
from tests.conftest import make_settings
from tests.test_api import ADMIN, client, ctx, make_order, tma  # noqa: F401

TOKEN = "admin-token-for-tests-abcdefghijkl"
BASE = "/api/v1/admin"


async def login(c, token=TOKEN, headers=None):
    return await c.post(f"{BASE}/session", json={"token": token}, headers=headers or {})


async def logged_in(c):
    r = await login(c)
    assert r.status_code == 200, r.text
    return r.json()["data"]["csrf"]


async def test_login_sets_hardened_cookie_and_returns_csrf(client):
    r = await login(client)
    cookie = r.headers["set-cookie"].lower()
    assert r.json()["data"]["authenticated"] is True and len(r.json()["data"]["csrf"]) >= 24
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api/v1/admin" in cookie and "max-age=28800" in cookie
    assert TOKEN not in r.text and TOKEN not in cookie


async def test_wrong_token_is_rejected_and_rate_limited(client):
    codes = [(await login(client, f"salah-{i}")).status_code for i in range(12)]
    assert codes[:10] == [401] * 10 and 429 in codes
    assert "set-cookie" not in (await login(client, "salah")).headers


async def test_session_status_and_cookie_auth_for_reads(client):
    assert (await client.get(f"{BASE}/session")).json()["data"] == {"authenticated": False}
    assert (await client.get(f"{BASE}/stats")).status_code == 401
    csrf = await logged_in(client)
    status = (await client.get(f"{BASE}/session")).json()["data"]
    assert status["authenticated"] and status["csrf"] == csrf
    assert (await client.get(f"{BASE}/stats")).status_code == 200


async def test_state_changing_calls_with_cookie_require_csrf(client):
    csrf = await logged_in(client)
    body = {"sku": "NEW-1", "name": "Produk Baru", "price_idr": 10000, "kind": "link", "payload": "https://x.y"}
    no_token = await client.post(f"{BASE}/products", json=body)
    wrong = await client.post(f"{BASE}/products", json=body, headers={"X-CSRF-Token": "x" * 32})
    ok = await client.post(f"{BASE}/products", json=body, headers={"X-CSRF-Token": csrf})
    assert (no_token.status_code, wrong.status_code, ok.status_code) == (403, 403, 201)
    assert no_token.json()["error"]["code"] == "csrf"


async def test_cross_origin_requests_are_rejected_even_with_valid_csrf(client):
    csrf = await logged_in(client)
    body = {"sku": "NEW-2", "name": "Produk Dua", "price_idr": 10000, "kind": "link", "payload": "https://x.y"}
    evil = await client.post(f"{BASE}/products", json=body, headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example"})
    null = await client.post(f"{BASE}/products", json=body, headers={"X-CSRF-Token": csrf, "Origin": "null"})
    same = await client.post(f"{BASE}/products", json=body, headers={"X-CSRF-Token": csrf, "Origin": "http://test"})
    assert (evil.status_code, null.status_code, same.status_code) == (403, 403, 201)
    assert evil.json()["error"]["code"] == "bad_origin"
    assert (await login(client, headers={"Origin": "https://evil.example"})).status_code == 403


async def test_bearer_token_still_works_without_csrf(client):
    body = {"sku": "NEW-3", "name": "Produk Tiga", "price_idr": 10000, "kind": "link", "payload": "https://x.y"}
    assert (await client.post(f"{BASE}/products", json=body, headers=ADMIN)).status_code == 201


async def test_tampered_expired_and_foreign_sessions_are_rejected(client, ctx):
    await logged_in(client)
    good = client.cookies.get(SESSION_COOKIE)
    body, sig = good.split(".")
    for forged in (f"{body}.{sig[:-2]}AA", f"{body}x.{sig}", "garbage", f"{body}.", "a.b.c", "x" * 700):
        client.cookies.set(SESSION_COOKIE, forged, path="/api/v1/admin")
        assert (await client.get(f"{BASE}/stats")).status_code == 401
    expired, _ = make_session(ctx.settings, now=time.time() - 3600 * 9)
    assert read_session(ctx.settings, expired) is None
    other, _ = make_session(make_settings(admin_api_token="another-admin-token-0123456789abcd"))
    assert read_session(ctx.settings, other) is None


async def test_changing_admin_token_revokes_existing_sessions(db, notifier, seeded, tmp_path):
    s1 = make_settings(tmp_path)
    cookie, _ = make_session(s1)
    s2 = make_settings(tmp_path, admin_api_token="rotated-admin-token-0123456789abcd")
    assert read_session(s1, cookie) is not None and read_session(s2, cookie) is None


async def test_logout_requires_csrf_and_clears_cookie(client):
    csrf = await logged_in(client)
    assert (await client.delete(f"{BASE}/session")).status_code == 403
    out = await client.delete(f"{BASE}/session", headers={"X-CSRF-Token": csrf})
    assert out.status_code == 200 and "max-age=0" in out.headers["set-cookie"].lower()
    assert (await client.get(f"{BASE}/stats")).status_code == 401


async def test_login_disabled_when_admin_token_not_configured(db, notifier, seeded, tmp_path):
    s = make_settings(tmp_path, admin_api_token="")
    c = build_context(s, db=db, notifier=notifier)
    app = create_app(s, ctx=c, run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://test") as cl:
            r = await cl.post(f"{BASE}/session", json={"token": "apa-saja"})
            assert r.status_code == 503 and r.json()["error"]["code"] == "admin_not_configured"
            assert (await cl.get(f"{BASE}/stats")).status_code == 401
            assert (await cl.get(f"{BASE}/stats", headers={"Authorization": "Bearer "})).status_code == 401


async def test_login_payload_validation(client):
    for bad in ({}, {"token": ""}, {"token": 123}, {"token": "x" * 300}, {"token": "a", "extra": 1}):
        assert (await client.post(f"{BASE}/session", json=bad)).status_code == 422


# --- Endpoint dashboard -----------------------------------------------------------------------


async def _paid_order(client, skus, uid=1001, name="Budi", event="e1"):
    headers = tma(uid, name)
    order = (await make_order(client, skus, headers=headers)).json()["data"]
    await client.post(f"{BASE}/dev/simulate-payment", json={"order_id": order["id"], "event_id": event}, headers=ADMIN)
    return order


async def test_overview_kpis_series_and_attention(client):
    await _paid_order(client, [("EBOOK", 2)], event="a")
    await _paid_order(client, [("KEY-1", 1)], uid=1002, name="Sari", event="b")
    pending = (await make_order(client, [("TPL", 1)] if False else [("EBOOK", 3)], headers=tma(1002, "Sari"))).json()["data"]
    review = (await make_order(client, [("KEY-1", 1)], headers=tma(1001, "Budi"))).json()["data"]
    await client.post(f"{BASE}/dev/simulate-payment", json={"order_id": review["id"], "amount": review["total"] - 1, "event_id": "short"}, headers=ADMIN)
    data = (await client.get(f"{BASE}/overview", headers=ADMIN)).json()["data"]
    assert data["revenue"]["today"]["idr"] == 100_000 + 150_000
    assert data["revenue"]["d7"]["idr"] == data["revenue"]["d30"]["idr"] == 250_000
    assert len(data["series"]) == 14 and data["series"][-1]["revenue_idr"] == 250_000 and data["series"][-1]["paid_orders"] == 2
    assert data["series"][-1]["orders"] == 4 and data["orders_30d"] == 4 and data["paid_30d"] == 2 and data["conversion_30d"] == 0.5
    assert data["counts"]["needs_review"] == 1 and data["counts"]["pending_orders"] == 1 and data["counts"]["users"] == 2
    assert data["attention_total"] >= 1
    kinds = {i["kind"] for i in data["attention"]}
    assert "order_review" in kinds and any(i["ref"] == review["id"] for i in data["attention"])
    assert data["top_products"][0]["sku"] in {"KEY-1", "EBOOK"} and data["top_products"][0]["revenue"] == 150_000
    assert any(p["sku"] == "KEY-1" for p in data["low_stock"]) or data["low_stock"] == []
    assert pending["id"]


async def test_overview_empty_database_and_days_bounds(client):
    data = (await client.get(f"{BASE}/overview?days=7", headers=ADMIN)).json()["data"]
    assert data["revenue"]["d30"] == {"idr": 0, "xtr": 0} and data["conversion_30d"] is None and len(data["series"]) == 7
    assert data["attention"] == [] and data["attention_total"] == 0
    for bad in ("days=3", "days=500", "days=x"):
        assert (await client.get(f"{BASE}/overview?{bad}", headers=ADMIN)).status_code == 422


async def test_refunded_orders_do_not_count_as_revenue(client):
    order = await _paid_order(client, [("EBOOK", 1)])
    await client.post(f"{BASE}/orders/{order['id']}/refund", json={"manual_done": True}, headers=ADMIN)
    data = (await client.get(f"{BASE}/overview", headers=ADMIN)).json()["data"]
    assert data["revenue"]["d30"]["idr"] == 0 and data["paid_30d"] == 0


async def test_users_list_search_stats_and_pagination(client):
    await _paid_order(client, [("EBOOK", 1)], uid=1001, name="Budi", event="a")
    await _paid_order(client, [("EBOOK", 2)], uid=1002, name="Sari", event="b")
    await client.post("/api/v1/miniapp/checkin", headers=tma(1001, "Budi"))
    allu = (await client.get(f"{BASE}/users", headers=ADMIN)).json()["data"]
    by = {u["tg_id"]: u for u in allu}
    assert by[1001]["orders"] == 1 and by[1001]["spend_idr"] == 50_000 and by[1001]["points"] == 10
    assert by[1002]["spend_idr"] == 100_000 and by[1002]["points"] == 0
    assert [u["tg_id"] for u in (await client.get(f"{BASE}/users?q=sari", headers=ADMIN)).json()["data"]] == [1002]
    assert [u["tg_id"] for u in (await client.get(f"{BASE}/users?q=@Budi", headers=ADMIN)).json()["data"]] == [1001]
    assert [u["tg_id"] for u in (await client.get(f"{BASE}/users?q=1002", headers=ADMIN)).json()["data"]] == [1002]
    assert (await client.get(f"{BASE}/users?q=%25", headers=ADMIN)).json()["data"] == []
    assert (await client.get(f"{BASE}/users?q=_", headers=ADMIN)).json()["data"] == []
    page = (await client.get(f"{BASE}/users?limit=1", headers=ADMIN)).json()
    assert len(page["data"]) == 1 and page["meta"]["next_cursor"]
    assert (await client.get(f"{BASE}/users?limit=1&before_id={page['meta']['next_cursor']}", headers=ADMIN)).json()["meta"]["next_cursor"] is None
    await client.post(f"{BASE}/users/1002/ban", json={"banned": True}, headers=ADMIN)
    assert [u["tg_id"] for u in (await client.get(f"{BASE}/users?banned=true", headers=ADMIN)).json()["data"]] == [1002]
    assert (await client.get(f"{BASE}/users?limit=0", headers=ADMIN)).status_code == 422


async def test_anonymized_users_are_hidden_from_the_list(client):
    await client.get("/api/v1/miniapp/me", headers=tma(1001, "Budi"))
    await client.post(f"{BASE}/users/1001/anonymize", headers=ADMIN)
    users = (await client.get(f"{BASE}/users", headers=ADMIN)).json()["data"]
    assert [u["tg_id"] for u in users] == [1002]


async def test_orders_search_by_code_buyer_and_tg_id(client):
    a = await _paid_order(client, [("EBOOK", 1)], uid=1001, name="Budi", event="a")
    b = await _paid_order(client, [("EBOOK", 2)], uid=1002, name="Sari", event="b")
    ids = lambda r: [o["id"] for o in r.json()["data"]]
    assert ids(await client.get(f"{BASE}/orders?q={a['id'][4:9]}", headers=ADMIN)) == [a["id"]]
    assert ids(await client.get(f"{BASE}/orders?q=sari", headers=ADMIN)) == [b["id"]]
    assert ids(await client.get(f"{BASE}/orders?q=1001", headers=ADMIN)) == [a["id"]]
    assert ids(await client.get(f"{BASE}/orders?q=%25", headers=ADMIN)) == []
    assert len(ids(await client.get(f"{BASE}/orders?q=&status=fulfilled", headers=ADMIN))) == 2


async def test_stock_detail_and_knowledge_crud(client):
    stock = (await client.get(f"{BASE}/products/KEY-1/stock", headers=ADMIN)).json()["data"]
    assert (stock["available"], stock["reserved"], stock["sold"]) == (3, 0, 0)
    await make_order(client, [("KEY-1", 2)])
    assert (await client.get(f"{BASE}/products/KEY-1/stock", headers=ADMIN)).json()["data"]["reserved"] == 2
    assert (await client.get(f"{BASE}/products/NOPE/stock", headers=ADMIN)).status_code == 404
    created = await client.post(f"{BASE}/knowledge", json={"title": "Kebijakan", "content": "Refund hanya jika produk belum terkirim atau ganda."}, headers=ADMIN)
    assert created.status_code == 201
    docs = (await client.get(f"{BASE}/knowledge", headers=ADMIN)).json()["data"]
    assert docs[0]["title"] == "Kebijakan" and docs[0]["chunks"] >= 1
    doc = (await client.get(f"{BASE}/knowledge/{docs[0]['id']}", headers=ADMIN)).json()["data"]
    assert "Refund" in doc["content"]
    assert (await client.delete(f"{BASE}/knowledge/{docs[0]['id']}", headers=ADMIN)).status_code == 200
    assert (await client.get(f"{BASE}/knowledge", headers=ADMIN)).json()["data"] == []
    assert (await client.delete(f"{BASE}/knowledge/999", headers=ADMIN)).status_code == 404


async def test_service_detail_tickets_all_and_product_payload(client, ctx):
    from app.models import User
    from app.services import service_requests as sr
    from app.services.ai import answer_question

    async with ctx.db.begin() as s:
        u = await s.get(User, 1)
        req = await sr.create_service_request(s, ctx.settings, u, category="setup_bot", title="Bot toko", details="Detail kebutuhan bot toko saya.", budget_idr=1_000_000, contact="@budi")
        ans = await answer_question(s, ctx.settings, u, "Pertanyaan yang tidak ada jawabannya sama sekali")
    detail = (await client.get(f"{BASE}/service-requests/{req.public_id}", headers=ADMIN)).json()["data"]
    assert detail["contact"] == "@budi" and detail["category_label"] == "Setup bot toko"
    assert (await client.get(f"{BASE}/service-requests/JASA-NOPE", headers=ADMIN)).status_code == 404
    await client.post(f"{BASE}/tickets/{ans.ticket_id}/answer", json={"answer": "Sudah kami cek."}, headers=ADMIN)
    assert (await client.get(f"{BASE}/tickets", headers=ADMIN)).json()["data"] == []
    assert len((await client.get(f"{BASE}/tickets?status=all", headers=ADMIN)).json()["data"]) == 1
    products = (await client.get(f"{BASE}/products", headers=ADMIN)).json()["data"]
    assert {p["sku"]: p["payload"] for p in products}["EBOOK"] == "https://example.com/ebook"


async def test_admin_dashboard_requires_auth_on_every_new_endpoint(client):
    for path in ("/overview", "/users", "/products/KEY-1/stock", "/knowledge", "/knowledge/1", "/service-requests/X", "/audit", "/payments/summary"):
        assert (await client.get(f"{BASE}{path}")).status_code == 401, path
    assert (await client.delete(f"{BASE}/knowledge/1")).status_code == 401


async def test_dashboard_static_page_is_served_with_strict_headers(client):
    r = await client.get("/admin/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-cache"
    assert (await client.get("/api/v1/admin/session")).headers["cache-control"] == "no-store"


async def test_dashboard_can_be_disabled(db, notifier, seeded, tmp_path):
    s = make_settings(tmp_path, admin_dashboard=False)
    c = build_context(s, db=db, notifier=notifier)
    app = create_app(s, ctx=c, run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://test") as cl:
            assert (await cl.get("/admin/")).status_code == 404


# ---- Pemeriksaan statis berkas dasbor (tanpa browser) ----
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "app" / "admin" / "static"


def _js_files():
    return sorted((STATIC / "js").rglob("*.js"))


def test_admin_js_never_uses_unsafe_dom_sinks():
    banned = [r"\.innerHTML", r"\.outerHTML", r"insertAdjacentHTML", r"document\.write", r"\beval\(", r"new Function\(", r"setAttribute\(\s*[\"']style[\"']", r"\.cssText"]
    for f in _js_files():
        src = f.read_text(encoding="utf-8")
        for pat in banned:
            assert not re.search(pat, src), f"{f.name}: pola terlarang {pat}"


def test_admin_html_has_no_inline_script_or_style():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)
    assert not re.search(r"\sstyle=", html)
    assert not re.search(r"\son[a-z]+=", html)
    assert "<style" not in html
    assert not re.search(r"https?://(?!www\.w3\.org)", html.replace("data:image/svg+xml", ""))


def test_admin_js_element_ids_exist_in_html():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    ids = set(re.findall(r'\bid="([^"]+)"', html))
    for name in ("main.js", "ui.js"):
        src = (STATIC / "js" / name).read_text(encoding="utf-8")
        used = set(re.findall(r'(?:\$|getElementById)\(\s*"([a-z0-9-]+)"\s*\)', src))
        static_used = {i for i in used if not i.startswith(("mf-", "p-", "kb-", "stock-", "svc-"))}
        assert static_used <= ids, f"{name}: id tidak ada di index.html: {static_used - ids}"


def test_admin_js_modules_parse_as_es_modules(tmp_path):
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node tidak terpasang")
    for f in _js_files():
        copy = tmp_path / (f.stem + ".mjs")
        copy.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
        r = subprocess.run([node, "--check", str(copy)], capture_output=True, text=True)
        assert r.returncode == 0, f"{f.name}: {r.stderr[:300]}"


def test_admin_font_and_css_served(client_factory=None):
    assert (STATIC / "fonts" / "Inter-latin-wght.woff2").stat().st_size > 10_000
    css = (STATIC / "css" / "admin.css").read_text(encoding="utf-8")
    for cls in ("span-3", "span-4", "span-8", "kpis", "drawer"):
        assert cls in css
