# TODO: Flagship Bot Ethermind

Tumpukan: Python 3.13, aiogram 3, FastAPI, SQLAlchemy 2 async, SQLite (dev) siap Postgres, pytest. Satu bot, tiga tier lewat toggle. Semua pembayaran, pengiriman, dan stok dikerjakan **backend dulu, teruji**, baru bot dan mini app di atasnya.

Legenda: `[ ]` belum, `[x]` selesai. Nomor fase = urutan kerja. Setiap fase berakhir dengan tes hijau.

## Tier dan toggle (satu kodebase)
| Modul | Basic | Pro | Flagship | Env override |
|---|:-:|:-:|:-:|---|
| Toko produk digital (katalog, order, bayar, kirim, stok) | ya | ya | ya | `FEATURE_SHOP` |
| Pesanan jasa ke dashboard admin | - | ya | ya | `FEATURE_SERVICE_ORDERS` |
| Asisten AI FAQ + hand-off admin | - | ya | ya | `FEATURE_AI` |
| Mini app katalog | - | - | ya | `FEATURE_MINIAPP` |
| Poin check-in komunitas | - | - | ya | `FEATURE_LOYALTY` |

Pilih dengan `TIER=basic|pro|flagship|custom`. `custom` memakai flag eksplisit. Flag eksplisit selalu menang atas preset tier. Modul yang mati tidak memuat router bot, route API, atau tabel yang dipakainya.

## Fase 0: Fondasi
- [x] Struktur proyek, `pyproject`/requirements, venv, `.env.example`, `.gitignore`
- [x] `config.py`: validasi saat start (gagal cepat), rahasia memakai `SecretStr`, preset tier + override, daftar admin
- [x] `db.py`: engine async, session scope, SQLite WAL + `busy_timeout` + foreign keys, siap URL Postgres
- [x] `errors.py`: hierarki `AppError` (kode, status HTTP, pesan aman untuk pengguna)
- [x] Logging terstruktur, redaksi token dan data pribadi
- [x] Tes: tier preset, override flag, config tidak valid gagal saat start

## Fase 1: Model data dan aturan inti
- [x] Model: User, Product, StockItem, Order, OrderLine, Payment, Delivery, ServiceRequest, KnowledgeDoc/Chunk, Ticket, ProcessedUpdate, AuditLog, LoyaltyEvent
- [x] Uang selalu bilangan bulat (Rupiah atau Stars), tanpa float
- [x] Mesin status Order (PENDING, PAID, FULFILLED, EXPIRED, CANCELLED, NEEDS_REVIEW, REFUNDED) dengan transisi tervalidasi
- [x] Indeks unik: (provider, event_id) pembayaran, kode order publik, SKU, (user, jenis, hari) poin
- [x] Tes: transisi ilegal ditolak, constraint unik bekerja

## Fase 2: Toko dan stok (anti kasus tepi)
- [x] Katalog: produk aktif, harga IDR dan Stars, jenis (file, key, link, manual)
- [x] `create_order`: validasi qty, batas baris, produk nonaktif/tidak ada, mata uang tanpa harga, batas order pending per pengguna, snapshot harga dan nama
- [x] Reservasi stok atomik (key terbatas): tidak bisa oversell di bawah konkurensi, `SKIP LOCKED` di Postgres
- [x] Kedaluwarsa order: sweeper idempoten, stok dilepas
- [x] Batalkan order oleh pengguna
- [x] Tes: beli stok terakhir bersamaan (N task, hanya 1 menang), harga tidak bisa dimanipulasi dari klien, kedaluwarsa melepas stok dan idempoten

## Fase 3: Pembayaran dan pengiriman (inti keamanan uang)
- [x] Antarmuka `PaymentProvider`; provider `mock` (dev/tes), `signed_webhook` generik (HMAC + toleransi waktu), dan Telegram Stars
- [x] `confirm_payment` idempoten: webhook ganda, event ulang, urutan terbalik
- [x] Jumlah atau mata uang tidak cocok: order masuk NEEDS_REVIEW, tidak dikirim
- [x] Bayar setelah kedaluwarsa: pulihkan jika stok masih ada, jika tidak NEEDS_REVIEW + penanda refund
- [x] Bayar dua kali untuk order yang sama, bayar untuk order dibatalkan, order tidak dikenal: dicatat dan ditandai refund
- [x] Pengiriman: idempoten (tidak terkirim ganda), item key terjual tepat sekali, retry dengan backoff, pengguna memblokir bot, admin diberi tahu
- [x] Refund (Stars via API, lainnya dicatat manual) dengan audit
- [x] Tes: seluruh kasus di atas, termasuk webhook bersamaan untuk order yang sama

## Fase 4: Pesanan jasa, AI, poin
- [x] Pesanan jasa: formulir bertahap, batas panjang, sanitasi, status (baru, dikutip, diterima, jalan, selesai, batal), notifikasi admin
- [x] AI: basis pengetahuan dengan chunk, pencarian token-overlap tanpa API key, ambang minimum, hand-off ke tiket jika ragu, batas panjang input, anti prompt injection (jawab hanya dari konteks), adapter LLM opsional
- [x] Poin: check-in harian sekali per hari zona WIB (Asia/Jakarta), batas poin
- [x] Tes: formulir tidak valid, pertanyaan di luar basis pengetahuan menghasilkan tiket, teks injeksi tidak membocorkan prompt, check-in dua kali di hari yang sama, batas hari WIB

## Fase 5: API (FastAPI)
- [x] Webhook Telegram (header secret, dedupe `update_id`), webhook pembayaran per provider
- [x] API admin (token bearer, perbandingan konstan): order, refund, stok massal (deduplikasi), produk, pesanan jasa, tiket, basis pengetahuan, statistik
- [x] API mini app: validasi `initData` (HMAC, umur data), katalog, buat order, status order
- [x] Penanganan error seragam `{error:{code,message,details}}`, tanpa stack trace ke klien
- [x] Batas laju per pengguna dan per IP, ukuran body dibatasi, CORS ketat, `/health`
- [x] Tes: auth admin, initData valid/kedaluwarsa/dimanipulasi, tanda tangan webhook salah/lama, amplop error, batas laju

## Fase 6: Bot (aiogram)
- [x] Router per modul, dimuat sesuai toggle
- [x] Middleware: dedupe update, throttling, upsert pengguna, blokir pengguna terlarang, penangan error global
- [x] Alur toko: katalog, detail, beli, QRIS (QR dari payload provider) atau invoice Stars, pre-checkout, riwayat
- [x] Alur jasa, AI, poin, perintah admin
- [x] Tombol mini app (hanya jika `FEATURE_MINIAPP`)
- [x] Mode polling (dev) dan webhook (produksi)

## Fase 7: Mini app (setelah backend stabil)
- [x] Katalog dan keranjang statis (HTML/JS ringan) yang memanggil API mini app
- [x] Status order dan riwayat

## Fase 8: Seed, dokumentasi, uji akhir
- [x] Data demo (produk, FAQ, stok) dan skrip seed
- [x] README: cara menjalankan, tabel toggle, variabel lingkungan, ringkasan keamanan
- [x] Skenario uji end-to-end: pesan, bayar (mock), kirim, refund
- [x] Cakupan tes 80% atau lebih pada modul inti uang dan stok (pembayaran, pengiriman, pesanan 93-97%)
- [x] Tinjauan keamanan memakai daftar skill `security-review`

## Audit lanjutan (celah backend yang ditemukan dan ditutup)
- [x] Satu tagihan gateway per pesanan (`payment_charges`), QR tidak membuat charge baru tiap diminta
- [x] Pembeli diberi tahu saat pembayaran ditinjau, ganda, atau di-refund
- [x] Dobel-tap checkout memakai ulang pesanan pending identik
- [x] Penghapusan data pribadi (UU PDP): `/hapusdata` di bot dan `users/{tg_id}/anonymize` di API
- [x] Ban/unban dan log audit lewat API admin
- [x] Validasi `initData` memuat field `signature` (bug: sebelumnya dibuang sebelum HMAC)
- [x] Boolean API ketat (`"yes"` tidak lagi dianggap `true`)

## Yang tadinya belum bisa dilakukan
- [x] Postgres: seluruh suite dijalankan di Postgres 16 sungguhan (server tertanam via `TEST_DB=postgres`)
- [x] Alembic: migrasi awal, perintah `migrate`, uji naik/turun dan tanpa selisih dengan model di SQLite dan Postgres
- [x] Adapter Midtrans QRIS (dari dokumentasi resmi, diuji dengan transport tiruan)
- [x] Redis: pembatas laju bersama dan FSM bot tahan restart (diuji dengan fakeredis)
- [x] Adaptor LLM memakai SDK resmi `anthropic`, diuji dengan transport tiruan (refusal, token habis, error HTTP)
- [x] `scripts/check_bot.py`: pemeriksaan token, webhook, admin, `/health`, mini app (tanpa mengirim pesan)
- [x] Dockerfile dan docker-compose (belum dijalankan)

## Masih terbuka (butuh Anda)
- [ ] Uji dengan Telegram sungguhan: butuh `BOT_TOKEN`; jalankan `python -m scripts.check_bot` lalu uji manual
- [ ] Uji Midtrans di sandbox: butuh server key sandbox; cek juga format Basic auth dan host produksi
- [ ] Panggilan LLM dengan API key sungguhan
- [ ] Adapter Pakasir: dokumentasinya memblokir akses otomatis; tempel dokumentasi API-nya
- [ ] Jalankan `docker compose up --build` (daemon Docker belum aktif saat dibuat)
- [ ] Uji Redis asli (saat ini fakeredis)
- [ ] Versi WhatsApp: tidak ada, di luar lingkup

## Kriteria selesai backend
1. Semua tes hijau, cakupan modul uang dan stok 80% atau lebih
2. Tidak ada float untuk uang, tidak ada rahasia di log
3. Tidak ada jalur yang mengirim produk tanpa pembayaran terkonfirmasi sesuai jumlah
4. Webhook yang sama dikirim berkali-kali tidak mengubah hasil
5. Mengganti `TIER` tidak mengubah kode, hanya modul yang aktif
