"""Data demo: produk, stok, dan basis pengetahuan FAQ. Aman dijalankan berulang (upsert)."""
from __future__ import annotations

import hashlib

from app.config import Settings
from app.db import Database
from app.services.ai import ingest_document
from app.services.catalog import add_stock, upsert_product

FAQ = """Jam operasional: tim kami membalas Senin sampai Jumat pukul 09.00 sampai 17.00 WIB. Di luar jam itu bot tetap menerima pesanan otomatis.

Cara bayar: pilih produk, tekan Bayar QRIS, lalu scan kode QR dengan aplikasi bank atau e-wallet. Produk digital dikirim setelah pembayaran terkonfirmasi. Pembayaran QRIS dikonfirmasi admin, jadi prosesnya bisa memakan beberapa menit pada jam kerja.

Refund: refund hanya bisa jika produk belum terkirim atau terjadi pembayaran ganda. Hubungi admin dengan kode pesanan.

Paket pembuatan bot: dibayar DP 50% di awal, sisanya setelah bot berjalan di server klien. Basic selesai dalam 14 hari kerja sejak DP diterima dan kebutuhan disepakati.

Kepemilikan kode: untuk proyek pembuatan bot, seluruh kode menjadi milik klien tanpa biaya langganan platform bulanan.

Garansi: perbaikan error gratis selama 30 hari setelah serah terima, dengan respons maksimal 1 hari kerja.

Perbedaan paket: Basic untuk toko produk digital. Pro menambah form pesanan jasa ke dashboard dan asisten AI yang menjawab dari dokumen klien lalu mengoper ke admin jika ragu. Flagship menambah mini app katalog dan poin check-in komunitas.

Bot ini khusus Telegram, bukan WhatsApp."""

# Stars hanya untuk produk digital yang dikirim di dalam Telegram. Jasa ditagih lewat QRIS.
# Tautan example.com adalah penampung: ganti dengan tautan unduhan asli sebelum dijual.
CATALOG = [
    dict(
        sku="EBOOK-TOKO-DIGITAL", name="E-book Memulai Toko Digital Otomatis",
        description=(
            "Panduan langkah demi langkah membuka toko produk digital di Telegram: memilih produk, menyusun katalog, "
            "menentukan harga, sampai alur pembayaran dan pengiriman otomatis.\n\n"
            "Cocok untuk pemula yang belum pernah jualan produk digital.\n"
            "Format: tautan unduhan, dikirim otomatis setelah pembayaran terkonfirmasi."
        ),
        price_idr=49_000, price_stars=40, kind="link", payload="https://example.com/ebook-toko-digital", max_per_order=1,
    ),
    dict(
        sku="KIT-FAQ-AI", name="Template FAQ dan Persona Asisten AI",
        description=(
            "Kerangka siap isi untuk menyusun FAQ dan gaya bicara asisten AI toko Anda: arketipe Ramah, Ahli, dan Mesin, "
            "daftar frasa yang sebaiknya dihindari, serta contoh pasangan tanya-jawab ideal.\n\n"
            "Kompatibel dengan menu Persona AI di dasbor admin Ethermind Flagship.\n"
            "Format: tautan unduhan, dikirim otomatis."
        ),
        price_idr=79_000, price_stars=55, kind="link", payload="https://example.com/kit-faq-ai", max_per_order=1,
    ),
    dict(
        sku="KIT-KATALOG", name="Starter Kit Katalog dan Teks Jualan",
        description=(
            "Template katalog produk, deskripsi produk, dan balasan pelanggan yang umum dipakai toko digital: "
            "sapaan, konfirmasi pesanan, pengiriman, dan penanganan komplain.\n\n"
            "Format: tautan unduhan, dikirim otomatis."
        ),
        price_idr=99_000, price_stars=70, kind="link", payload="https://example.com/kit-katalog", max_per_order=1,
    ),
    dict(
        sku="LISENSI-BOT-TOKO", name="Lisensi Template Bot Toko (1 bot)",
        description=(
            "Kunci lisensi untuk satu bot. Dikirim otomatis setelah pembayaran terkonfirmasi, satu kunci per unit.\n\n"
            "Satu kunci hanya berlaku untuk satu bot. Simpan kunci Anda; kunci yang sudah terkirim tidak bisa dikirim ulang."
        ),
        price_idr=199_000, price_stars=130, kind="key", max_per_order=3,
    ),
    dict(
        sku="KONSULTASI-30", name="Konsultasi Setup Bot 30 Menit",
        description=(
            "Sesi daring 30 menit untuk membahas kebutuhan bot toko Anda: alur pembelian, metode bayar, dan fitur yang perlu.\n\n"
            "Jadwal diatur admin lewat chat setelah pembayaran terkonfirmasi."
        ),
        price_idr=150_000, kind="manual", max_per_order=1,
    ),
    dict(
        sku="KONSULTASI-60", name="Konsultasi Setup Bot 60 Menit",
        description=(
            "Sesi daring 60 menit: pembahasan kebutuhan, tinjauan alur pesanan, dan rekomendasi paket yang sesuai anggaran Anda.\n\n"
            "Jadwal diatur admin lewat chat setelah pembayaran terkonfirmasi."
        ),
        price_idr=250_000, kind="manual", max_per_order=1,
    ),
    dict(
        sku="AUDIT-BOT", name="Audit Bot Telegram Anda",
        description=(
            "Peninjauan bot Telegram yang sudah Anda punya: alur pesanan, penanganan error, keamanan dasar, dan celah pembayaran. "
            "Hasilnya berupa daftar temuan dan saran perbaikan berurutan prioritas.\n\n"
            "Admin menghubungi Anda setelah pembayaran terkonfirmasi untuk meminta akses atau bahan yang dibutuhkan."
        ),
        price_idr=350_000, kind="manual", max_per_order=1,
    ),
    dict(
        sku="PAKET-BASIC-DP", name="Paket Basic: Toko Otomatis (DP 50%)",
        description=(
            "DP 50% dari harga paket Rp1.500.000. Sisanya dibayar setelah bot berjalan di server Anda.\n\n"
            "Isi: bot toko produk digital, katalog, pembayaran QRIS, stok, pengiriman otomatis, dasbor admin, "
            "pemasangan di server, pelatihan admin 30 menit, video panduan, garansi perbaikan error 30 hari.\n"
            "Pengerjaan 14 hari kerja sejak DP diterima dan kebutuhan disepakati. Kode sepenuhnya milik Anda."
        ),
        price_idr=750_000, kind="manual", max_per_order=1,
    ),
    dict(
        sku="PAKET-PRO-DP", name="Paket Pro (DP 50%)",
        description=(
            "DP 50% dari harga paket Rp2.900.000. Sisanya dibayar setelah bot berjalan.\n\n"
            "Semua isi Basic, ditambah form pesanan jasa yang masuk ke dasbor admin dan asisten AI yang hanya menjawab "
            "dari dokumen Anda, lalu mengoper ke admin jika ragu."
        ),
        price_idr=1_450_000, kind="manual", max_per_order=1,
    ),
    dict(
        sku="PAKET-FLAGSHIP-DP", name="Paket Flagship (DP 50%)",
        description=(
            "DP 50% dari harga paket Rp4.500.000. Sisanya dibayar setelah bot berjalan.\n\n"
            "Semua isi Pro, ditambah mini app katalog dan poin check-in komunitas."
        ),
        price_idr=2_250_000, kind="manual", max_per_order=1,
    ),
    dict(
        sku="PERAWATAN-BULANAN", name="Perawatan Bulanan Bot",
        description=(
            "Pemantauan server, pembaruan API Telegram, dan perbaikan kecil selama satu bulan. "
            "Opsional untuk klien yang sudah memakai bot Ethermind.\n\n"
            "Admin menghubungi Anda setelah pembayaran terkonfirmasi."
        ),
        price_idr=250_000, kind="manual", max_per_order=1,
    ),
]


def demo_keys(n: int) -> list[str]:
    """Kunci demo deterministik berformat ETH-XXXX-XXXX-XXXX, supaya seed aman diulang. Bukan kunci sungguhan."""
    keys = []
    for i in range(1, n + 1):
        h = hashlib.sha256(f"ethermind-demo-{i}".encode()).hexdigest().upper()
        keys.append(f"ETH-{h[:4]}-{h[4:8]}-{h[8:12]}")
    return keys


async def run(settings: Settings) -> None:
    db = Database(settings.database_url)
    await db.create_all()
    async with db.begin() as s:
        for order, item in enumerate(CATALOG, start=1):
            # Produk link masih berisi tautan penampung (example.com): nonaktif sampai tautan aslinya diisi lewat dasbor.
            await upsert_product(s, sort_order=order, **{"is_active": item["kind"] != "link", **item})
        await add_stock(s, "LISENSI-BOT-TOKO", demo_keys(15))
        await ingest_document(s, "FAQ Ethermind", FAQ)
    await db.dispose()
    print(f"Seed selesai: {len(CATALOG)} produk, 15 kunci lisensi demo, 1 dokumen FAQ.")
