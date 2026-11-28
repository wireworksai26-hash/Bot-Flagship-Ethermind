"""Data contoh yang kaya untuk melihat dasbor admin: pesanan 14 hari, pembeli, antrean tinjauan, tiket, jasa.

    python -m app.run migrate
    python -m app.run seed          # produk dan FAQ dasar
    python -m scripts.demo_data     # data contoh (hanya untuk dev/demo)

Menolak berjalan di APP_ENV=prod.
"""
from __future__ import annotations

import asyncio
import random
from datetime import timedelta

from sqlalchemy import func, select, update

from app.clock import utcnow
from app.config import Settings, load_settings
from app.db import Database
from app.models import Delivery, LoyaltyEvent, Order, Payment, Product, ServiceRequest, Ticket, User
from app.services import service_requests as sr
from app.services.ai import answer_question
from app.services.catalog import add_stock, upsert_product
from app.services.orders import ItemRequest, create_order
from app.services.payments import confirm_payment
from app.services.users import upsert_user

PEOPLE = [
    (7001, "budi_s", "Budi Santoso"), (7002, "sari.w", "Sari Wulandari"), (7003, "andi_p", "Andi Pratama"), (7004, "dewi_k", "Dewi Kartika"),
    (7005, "rizky.f", "Rizky Fadillah"), (7006, "maya_l", "Maya Lestari"), (7007, "fajar_h", "Fajar Hidayat"), (7008, "nadia_r", "Nadia Rahma"),
]


async def run(settings: Settings) -> None:
    if settings.is_prod:
        raise SystemExit("Data contoh tidak boleh dibuat di produksi.")
    rng = random.Random(42)
    db = Database(settings.database_url)
    await db.create_all()
    now = utcnow()

    async with db.begin() as s:
        await upsert_product(s, sku="TPL-NOTION", name="Template Katalog Notion", description="Template siap pakai untuk katalog produk digital.",
                             price_idr=75_000, kind="file", payload="BQACAgIAAxkBAAIDEMO", sort_order=4)
        await add_stock(s, "LISENSI-PRO", [f"DEMO-PRO-X{i:04d}" for i in range(11, 31)])
        users = {tg: await upsert_user(s, tg, un, name) for tg, un, name in PEOPLE}
        products = {p.sku: p for p in (await s.scalars(select(Product))).all()}
        for u in users.values():
            u.last_seen_at = now - timedelta(hours=rng.randint(1, 90))

    async def make_order(tg: int, items: list[tuple[str, int]], days_ago: float, *, outcome: str = "fulfilled", amount_delta: int = 0, event: str | None = None):
        async with db.begin() as s:
            user = await s.get(User, users[tg].id)
            order = await create_order(s, settings, user, [ItemRequest(products[sku].id, qty) for sku, qty in items], "IDR")
            ts = now - timedelta(days=days_ago, hours=rng.randint(0, 6))
            await s.execute(update(Order).where(Order.id == order.id).values(created_at=ts))
            oid, pid, total = order.id, order.public_id, order.total
        if outcome in ("pending",):
            return pid
        if outcome == "expired":
            async with db.begin() as s:
                await s.execute(update(Order).where(Order.id == oid).values(status="expired", expires_at=ts + timedelta(minutes=30)))
            return pid
        async with db.begin() as s:
            await confirm_payment(s, provider="mock", event_id=event or f"demo-{pid}", order_public_id=pid, amount=total + amount_delta, currency="IDR", now=ts + timedelta(minutes=3))
            await s.execute(update(Order).where(Order.id == oid, Order.status == "paid").values(paid_at=ts + timedelta(minutes=3)))
            if outcome == "fulfilled":
                await s.execute(update(Order).where(Order.id == oid).values(status="fulfilled", fulfilled_at=ts + timedelta(minutes=4)))
                await s.execute(update(Delivery).where(Delivery.order_id == oid).values(status="sent", sent_at=ts + timedelta(minutes=4)))
            elif outcome == "refunded":
                await s.execute(update(Order).where(Order.id == oid).values(status="refunded", needs_refund=False))
                await s.execute(update(Payment).where(Payment.order_id == oid).values(status="refunded"))
            elif outcome == "delivery_failed":
                await s.execute(update(Delivery).where(Delivery.order_id == oid).values(status="failed", attempts=6, last_error="TimeoutError"))
            elif outcome == "delivery_blocked":
                await s.execute(update(Delivery).where(Delivery.order_id == oid).values(status="blocked", attempts=1, last_error="user_blocked_bot"))
        return pid

    catalog = [("EBOOK-JUALAN", 1), ("EBOOK-JUALAN", 2), ("TPL-NOTION", 1), ("LISENSI-PRO", 1), ("KONSULTASI", 1), ("EBOOK-JUALAN", 3)]
    for day in range(13, -1, -1):
        for _ in range(rng.randint(1, 4) if day > 0 else 3):
            sku, qty = rng.choice(catalog)
            tg = rng.choice(list(users))
            outcome = "fulfilled" if sku != "KONSULTASI" else "paid_manual"
            if outcome == "paid_manual":
                await make_order(tg, [(sku, qty)], day + rng.random() * 0.5, outcome="paid")
            else:
                await make_order(tg, [(sku, qty)], day + rng.random() * 0.5, outcome="fulfilled")
    for day in (2, 4, 9):
        await make_order(rng.choice(list(users)), [("EBOOK-JUALAN", 1)], day, outcome="expired")
    await make_order(7003, [("TPL-NOTION", 1)], 6, outcome="refunded")
    review = await make_order(7004, [("LISENSI-PRO", 1)], 0.2, outcome="paid", amount_delta=-5_000, event="demo-short-1")
    await make_order(7002, [("EBOOK-JUALAN", 1)], 0.15, outcome="paid", amount_delta=5_000, event="demo-over-1")
    dup = await make_order(7005, [("EBOOK-JUALAN", 2)], 0.4, outcome="fulfilled")
    async with db.begin() as s:
        await confirm_payment(s, provider="mock", event_id="demo-dup-2", order_public_id=dup, amount=98_000, currency="IDR")
    await make_order(7006, [("TPL-NOTION", 1)], 0.1, outcome="delivery_failed")
    await make_order(7007, [("EBOOK-JUALAN", 1)], 0.3, outcome="delivery_blocked")
    await make_order(7008, [("LISENSI-PRO", 2)], 0.02, outcome="pending")

    async with db.begin() as s:
        specs = [
            (7001, "setup_bot", "Bot toko e-book dengan QRIS", "Saya jual e-book desain dan ingin bot otomatis: katalog, bayar QRIS, kirim file. Sekitar 15 produk.", 1_500_000, "@budi_s", "quoted"),
            (7002, "mini_app", "Mini app katalog kursus", "Butuh mini app untuk menampilkan 6 kelas online beserta jadwal dan tombol daftar.", 4_000_000, "sari@example.com", "in_progress"),
            (7005, "chatbot_ai", "Asisten AI untuk grup komunitas", "Grup saya 3.000 anggota, banyak pertanyaan berulang soal aturan dan iuran.", None, "0812-3456-7890", "new"),
            (7008, "perawatan", "Perawatan bot bulanan", "Bot sudah jalan, butuh pantau server dan perbaikan kecil tiap bulan.", 250_000, "@nadia_r", "done"),
        ]
        for tg, cat, title, details, budget, contact, status in specs:
            u = await s.get(User, users[tg].id)
            req = await sr.create_service_request(s, settings, u, category=cat, title=title, details=details, budget_idr=budget, contact=contact)
            if status != "new":
                path = {"quoted": ["quoted"], "in_progress": ["accepted", "in_progress"], "done": ["accepted", "in_progress", "done"]}[status]
                for step in path:
                    await sr.update_status(s, req.public_id, step, "admin", "Harga disepakati Rp1,5 juta, DP 50%." if step == "quoted" else None)
            await s.execute(update(ServiceRequest).where(ServiceRequest.id == req.id).values(created_at=now - timedelta(days=rng.randint(0, 5), hours=rng.randint(0, 10))))

        for tg, question in [(7003, "Apakah bisa kirim produk fisik ke luar kota?"), (7006, "Bagaimana cara upgrade dari Basic ke Pro nanti?"), (7001, "Apakah ada diskon untuk komunitas?")]:
            await answer_question(s, settings, await s.get(User, users[tg].id), question)
        first = await s.scalar(select(Ticket).order_by(Ticket.id))
        first.status, first.answer, first.answered_at = "answered", "Saat ini kami fokus produk digital, belum melayani pengiriman fisik.", now - timedelta(hours=5)

        for i, tg in enumerate((7001, 7002, 7004, 7001, 7002)):
            s.add(LoyaltyEvent(user_id=users[tg].id, kind="checkin", points=10, day=(now - timedelta(days=i)).date().isoformat()))
        total_orders = await s.scalar(select(func.count(Order.id)))
    await db.dispose()
    print(f"Data contoh dibuat: {len(PEOPLE)} pembeli, {total_orders} pesanan, {len(specs)} permintaan jasa, 3 tiket. Pesanan perlu tinjauan: {review}.")


if __name__ == "__main__":
    asyncio.run(run(load_settings()))
