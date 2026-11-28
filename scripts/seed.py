"""Data demo: produk, stok, dan basis pengetahuan FAQ. Aman dijalankan berulang (upsert)."""
from __future__ import annotations

from app.config import Settings
from app.db import Database
from app.services.ai import ingest_document
from app.services.catalog import add_stock, upsert_product

FAQ = """Jam operasional: tim kami membalas Senin sampai Jumat pukul 09.00 sampai 17.00 WIB. Di luar jam itu bot tetap menerima pesanan otomatis.

Cara bayar: pilih produk, tekan Bayar QRIS, lalu scan kode QR dengan aplikasi bank atau e-wallet. Produk dikirim otomatis beberapa detik setelah pembayaran terkonfirmasi.

Refund: refund hanya bisa jika produk belum terkirim atau terjadi pembayaran ganda. Hubungi admin dengan kode pesanan.

Kepemilikan kode: untuk proyek pembuatan bot, seluruh kode menjadi milik klien tanpa biaya langganan platform bulanan.

Garansi: perbaikan error gratis selama 30 hari setelah serah terima, dengan respons maksimal 1 hari kerja.

Waktu pengerjaan: paket Basic selesai dalam 14 hari kerja sejak DP diterima dan kebutuhan disepakati."""


async def run(settings: Settings) -> None:
    db = Database(settings.database_url)
    await db.create_all()
    async with db.begin() as s:
        await upsert_product(
            s, sku="EBOOK-JUALAN", name="E-book Panduan Jualan Digital", description="Panduan 60 halaman memulai toko digital otomatis.",
            price_idr=49_000, price_stars=40, kind="link", payload="https://example.com/ebook-demo", sort_order=1,
        )
        await upsert_product(
            s, sku="LISENSI-PRO", name="Lisensi Template Bot Pro", description="Kunci lisensi satu domain. Dikirim otomatis.",
            price_idr=150_000, price_stars=100, kind="key", max_per_order=3, sort_order=2,
        )
        await add_stock(s, "LISENSI-PRO", [f"DEMO-PRO-{i:04d}" for i in range(1, 11)])
        await upsert_product(
            s, sku="KONSULTASI", name="Konsultasi Setup Bot 30 Menit", description="Sesi daring, jadwal diatur admin setelah pembayaran.",
            price_idr=250_000, kind="manual", max_per_order=1, sort_order=3,
        )
        await ingest_document(s, "FAQ Ethermind", FAQ)
    await db.dispose()
    print("Seed selesai: 3 produk, 10 kunci lisensi demo, 1 dokumen FAQ.")
