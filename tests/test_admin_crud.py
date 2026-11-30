from app.services.paid_claim import reset_cooldowns
from tests.test_api import ADMIN, client, ctx, make_order, tma  # noqa: F401
from tests.test_qris_static import qclient  # noqa: F401


async def test_health_reports_build(client):
    data = (await client.get("/health")).json()
    assert data["status"] == "ok" and data["build"]


async def test_admin_cancel_pending_order_releases_stock(client):
    order = (await make_order(client, [("KEY-1", 2)])).json()["data"]
    stock = (await client.get("/api/v1/admin/products/KEY-1/stock", headers=ADMIN)).json()["data"]
    assert stock["available"] == 1 and stock["reserved"] == 2

    r = await client.post(f"/api/v1/admin/orders/{order['id']}/cancel", headers=ADMIN)
    assert r.status_code == 200 and r.json()["data"]["status"] == "cancelled"
    stock = (await client.get("/api/v1/admin/products/KEY-1/stock", headers=ADMIN)).json()["data"]
    assert stock["available"] == 3 and stock["reserved"] == 0

    again = await client.post(f"/api/v1/admin/orders/{order['id']}/cancel", headers=ADMIN)
    assert again.status_code == 409


async def test_admin_cannot_cancel_paid_order(client):
    order = (await make_order(client, [("EBOOK", 1)])).json()["data"]
    await client.post("/api/v1/admin/dev/simulate-payment", json={"order_id": order["id"]}, headers=ADMIN)
    r = await client.post(f"/api/v1/admin/orders/{order['id']}/cancel", headers=ADMIN)
    assert r.status_code == 409


async def test_cancel_requires_admin_and_known_order(client):
    assert (await client.post("/api/v1/admin/orders/ETH-AAAA2222/cancel")).status_code == 401
    assert (await client.post("/api/v1/admin/orders/ETH-AAAA2222/cancel", headers=ADMIN)).status_code == 404


async def test_delete_unused_product_but_not_one_with_orders(client):
    created = await client.post("/api/v1/admin/products", headers=ADMIN, json={
        "sku": "TEMP-1", "name": "Produk Sementara", "price_idr": 10_000, "kind": "manual"})
    assert created.status_code == 201
    assert (await client.delete("/api/v1/admin/products/TEMP-1", headers=ADMIN)).status_code == 200
    assert (await client.delete("/api/v1/admin/products/TEMP-1", headers=ADMIN)).status_code == 404

    await make_order(client, [("EBOOK", 1)])
    r = await client.delete("/api/v1/admin/products/EBOOK", headers=ADMIN)
    assert r.status_code == 409 and r.json()["error"]["code"] == "product_in_use"
    listing = (await client.get("/api/v1/admin/products", headers=ADMIN)).json()["data"]
    assert any(p["sku"] == "EBOOK" for p in listing)


async def test_delete_product_removes_its_stock(client):
    await client.post("/api/v1/admin/products", headers=ADMIN, json={
        "sku": "KEY-TMP", "name": "Kunci Sementara", "price_idr": 5_000, "kind": "key"})
    await client.post("/api/v1/admin/products/KEY-TMP/stock", headers=ADMIN, json={"secrets": ["AAAA-1111", "BBBB-2222"]})
    assert (await client.delete("/api/v1/admin/products/KEY-TMP", headers=ADMIN)).status_code == 200
    assert (await client.get("/api/v1/admin/products/KEY-TMP/stock/items", headers=ADMIN)).status_code == 404


async def test_stock_items_are_masked_and_only_available_ones_deletable(client):
    await client.post("/api/v1/admin/products", headers=ADMIN, json={
        "sku": "KEY-LONG", "name": "Kunci Panjang", "price_idr": 5_000, "kind": "key"})
    await client.post("/api/v1/admin/products/KEY-LONG/stock", headers=ADMIN, json={"secrets": ["ABCDEFGH-12345678-ZZZ", "SHORT"]})
    items = (await client.get("/api/v1/admin/products/KEY-LONG/stock/items", headers=ADMIN)).json()["data"]
    previews = {i["preview"] for i in items}
    assert "ABCD...ZZZ" in previews and "SHORT" in previews
    assert all("ABCDEFGH-12345678" not in i["preview"] for i in items)

    target = next(i for i in items if i["preview"] == "SHORT")
    assert (await client.delete(f"/api/v1/admin/products/KEY-LONG/stock/{target['id']}", headers=ADMIN)).status_code == 200
    stock = (await client.get("/api/v1/admin/products/KEY-LONG/stock", headers=ADMIN)).json()["data"]
    assert stock["available"] == 1

    # item produk lain tidak bisa dihapus lewat SKU yang salah
    other = (await client.get("/api/v1/admin/products/KEY-LONG/stock/items", headers=ADMIN)).json()["data"][0]
    assert (await client.delete(f"/api/v1/admin/products/KEY-1/stock/{other['id']}", headers=ADMIN)).status_code == 404

    # stok yang sedang dipesan tidak bisa dihapus
    await make_order(client, [("KEY-1", 1)])
    reserved = [i for i in (await client.get("/api/v1/admin/products/KEY-1/stock/items", headers=ADMIN)).json()["data"] if i["status"] == "reserved"]
    assert reserved
    r = await client.delete(f"/api/v1/admin/products/KEY-1/stock/{reserved[0]['id']}", headers=ADMIN)
    assert r.status_code == 409 and r.json()["error"]["code"] == "stock_not_available"


async def test_update_knowledge_document_in_place(client):
    a = await client.post("/api/v1/admin/knowledge", headers=ADMIN, json={"title": "FAQ Bayar", "content": "Pembayaran lewat QRIS dikonfirmasi admin dalam beberapa menit."})
    b = await client.post("/api/v1/admin/knowledge", headers=ADMIN, json={"title": "FAQ Refund", "content": "Refund hanya bisa bila produk belum terkirim ke pembeli."})
    assert a.status_code == 201 and b.status_code == 201
    docs = (await client.get("/api/v1/admin/knowledge", headers=ADMIN)).json()["data"]
    doc_a = next(d for d in docs if d["title"] == "FAQ Bayar")["id"]

    r = await client.put(f"/api/v1/admin/knowledge/{doc_a}", headers=ADMIN, json={
        "title": "FAQ Pembayaran", "content": "Pembayaran QRIS dikonfirmasi admin pada jam kerja, biasanya kurang dari satu jam."})
    assert r.status_code == 200 and r.json()["data"]["id"] == doc_a
    docs = (await client.get("/api/v1/admin/knowledge", headers=ADMIN)).json()["data"]
    assert len(docs) == 2 and any(d["title"] == "FAQ Pembayaran" and d["id"] == doc_a for d in docs)
    got = (await client.get(f"/api/v1/admin/knowledge/{doc_a}", headers=ADMIN)).json()["data"]
    assert "kurang dari satu jam" in got["content"]

    clash = await client.put(f"/api/v1/admin/knowledge/{doc_a}", headers=ADMIN, json={
        "title": "FAQ Refund", "content": "Isi baru yang cukup panjang untuk lolos validasi."})
    assert clash.status_code == 409
    missing = await client.put("/api/v1/admin/knowledge/99999", headers=ADMIN, json={
        "title": "Tidak ada", "content": "Isi baru yang cukup panjang untuk lolos validasi."})
    assert missing.status_code == 404
    short = await client.put(f"/api/v1/admin/knowledge/{doc_a}", headers=ADMIN, json={"title": "ok judul", "content": "pendek"})
    assert short.status_code == 422


async def test_claimed_orders_surface_for_admin_until_confirmed(qclient, notifier):
    reset_cooldowns()
    order = (await make_order(qclient, [("EBOOK", 1)])).json()["data"]
    oid = order["id"]

    before = (await qclient.get("/api/v1/admin/orders?claimed=true", headers=ADMIN)).json()["data"]
    assert before == []

    claim = await qclient.post(f"/api/v1/miniapp/orders/{oid}/claim-paid", headers=tma())
    assert claim.json()["data"]["result"] == "sent"

    rows = (await qclient.get("/api/v1/admin/orders?claimed=true", headers=ADMIN)).json()["data"]
    assert [r["id"] for r in rows] == [oid] and rows[0]["claimed"] is True
    allrows = (await qclient.get("/api/v1/admin/orders", headers=ADMIN)).json()["data"]
    assert next(r for r in allrows if r["id"] == oid)["claimed"] is True
    detail = (await qclient.get(f"/api/v1/admin/orders/{oid}", headers=ADMIN)).json()["data"]
    assert detail["claimed"] is True

    overview = (await qclient.get("/api/v1/admin/overview", headers=ADMIN)).json()["data"]
    assert overview["counts"]["claimed_pending"] == 1 and overview["attention_total"] >= 1
    assert any(i["kind"] == "order_claim" and i["ref"] == oid for i in overview["attention"])
    assert overview["build"]

    mine = (await qclient.get(f"/api/v1/miniapp/orders/{oid}", headers=tma())).json()["data"]
    assert mine["claimed"] is True  # status "menunggu verifikasi" ikut ke perangkat lain

    await qclient.post(f"/api/v1/admin/orders/{oid}/mark-paid", headers=ADMIN)
    assert (await qclient.get("/api/v1/admin/orders?claimed=true", headers=ADMIN)).json()["data"] == []
    overview = (await qclient.get("/api/v1/admin/overview", headers=ADMIN)).json()["data"]
    assert overview["counts"]["claimed_pending"] == 0


async def test_unclaimed_order_is_not_flagged(qclient):
    reset_cooldowns()
    order = (await make_order(qclient, [("EBOOK", 1)])).json()["data"]
    row = next(r for r in (await qclient.get("/api/v1/admin/orders", headers=ADMIN)).json()["data"] if r["id"] == order["id"])
    assert row["claimed"] is False
