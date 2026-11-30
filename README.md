# Ethermind Flagship Bot

Bot Telegram + mini app + backend untuk toko produk digital, pesanan jasa, asisten AI, dan poin komunitas. Satu kodebase, tiga tier lewat toggle.

Python 3.13, aiogram 3, FastAPI, SQLAlchemy 2 (async), Alembic, SQLite (dev) atau Postgres, Redis (opsional), pytest.

## Tier dan toggle

| Modul | basic | pro | flagship | override |
|---|:-:|:-:|:-:|---|
| Toko produk digital (katalog, order, bayar, kirim, stok) | ya | ya | ya | `FEATURE_SHOP` |
| Pesanan jasa ke dashboard admin | - | ya | ya | `FEATURE_SERVICE_ORDERS` |
| Asisten AI + hand-off ke admin | - | ya | ya | `FEATURE_AI` |
| Mini app katalog | - | - | ya | `FEATURE_MINIAPP` |
| Poin check-in komunitas | - | - | ya | `FEATURE_LOYALTY` |

`TIER=basic|pro|flagship|custom`. Flag eksplisit selalu menang atas preset (`custom` mulai dari semua mati). Modul yang mati tidak memuat router bot, route API, atau tombol menunya.

## Menjalankan (dev)

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
copy .env.example .env          # isi BOT_TOKEN, ADMIN_IDS, ADMIN_API_TOKEN, PAYMENT_HMAC_SECRET
.\.venv\Scripts\python -m app.run migrate   # buat skema (juga otomatis sebelum serve/polling)
.\.venv\Scripts\python -m app.run seed      # data demo
.\.venv\Scripts\python -m app.run polling   # bot + API + worker (dev)
.\.venv\Scripts\python -m scripts.check_bot # periksa token, webhook, admin, /health, mini app
.\.venv\Scripts\pytest                      # 343 tes (SQLite)
$env:TEST_DB="postgres"; .\.venv\Scripts\pytest   # suite yang sama di Postgres 16 tertanam
```

Produksi: `python -m app.run serve` dengan `APP_ENV=prod`, `PUBLIC_BASE_URL=https://...` di belakang reverse proxy HTTPS. Bot memakai webhook `/webhooks/telegram` dengan header secret. `/docs` hanya aktif di dev. Daftarkan domain mini app di BotFather.

Docker: `docker compose up --build` (Postgres + Redis + app). **Dockerfile dan compose belum pernah dijalankan** karena daemon Docker tidak aktif saat dibuat; TLS tidak disertakan.

## Mini app (tampilan)

Tampilannya mengikuti referensi `finexy_financial_dashboard.html`: cangkang membulat, kartu putih `24px`, navigasi pil mengambang di bawah, kartu poin oranye, meteran stok bergaris diagonal, tema terang/gelap (mengikuti Telegram, bisa diganti dan tersimpan), toast, dan sheet pembayaran dengan hitung mundur dan QR.

Referensi itu memakai Tailwind CDN dan Google Fonts, yang melanggar CSP ketat mini app (tanpa skrip/gaya inline, tanpa host luar). Jadi token desainnya diport ke `style.css` sendiri dan font Inter (OFL) disimpan lokal di `static/fonts/`. Kontras warna diperiksa terhadap WCAG AA, dan tes menjaga: tidak ada Tailwind/Google Fonts, tidak ada `innerHTML`, tidak ada gaya inline, dan token tema gelap selalu punya padanan di tema terang.

Belum ada: gambar produk (kolom `image_url` belum ada di model, sementara memakai inisial), form pesanan jasa di dalam mini app, dan **dashboard admin web**. Referensi dashboard adalah templat statis berisi data palsu; belum disambungkan ke API admin.

## Pembayaran

| Provider | Untuk | Cara kerja |
|---|---|---|
| `stars` | Telegram Stars (XTR) | Invoice di dalam Telegram, `pre_checkout_query` divalidasi (pemilik, status, kedaluwarsa, jumlah), refund lewat Bot API |
| `midtrans` | QRIS lewat Midtrans Core API | Charge `payment_type=qris` (sekali per pesanan, disimpan), notifikasi HTTP dengan `signature_key` SHA-512 |
| `qris` | Gateway QRIS apa pun | Webhook JSON bertanda tangan HMAC-SHA256 (`X-Timestamp`, `X-Signature`) ke `/webhooks/payments/qris` |
| `mock` | Demo dan tes | Sama dengan `qris`, **ditolak saat `APP_ENV=prod`**; tombol simulasi di bot dan `POST /api/v1/admin/dev/simulate-payment` |

Aturan Telegram: produk atau jasa digital yang dibayar **di dalam** Telegram wajib Stars; QRIS adalah checkout eksternal lewat gateway. Putuskan kebijakan mana untuk klien Anda.

**Adapter Pakasir tidak ada.** Dokumentasinya menolak akses otomatis (HTTP 403), dan saya tidak menulis adapter dari ingatan. Tempel dokumentasi API-nya (endpoint buat transaksi, field webhook, cara autentikasi) lalu adapter dibuat mengikuti pola `app/payments/midtrans.py`.

## Struktur

```
app/
  config.py        konfigurasi, tier, validasi saat start (gagal cepat)
  db.py            engine async; SQLite: WAL + BEGIN IMMEDIATE
  models.py        tabel; uang selalu bilangan bulat
  states.py        mesin status order dan jasa
  services/        orders, payments, charges, delivery, catalog, ai, loyalty, service_requests,
                   checkout, privacy, admin_ops, payment_flow
  payments/        provider: midtrans, signed webhook (qris/mock), stars
  api/             FastAPI: webhook, admin, mini app
  bot/             aiogram: middleware, handler per modul, notifier
  miniapp/static/  HTML/JS/CSS tanpa inline (patuh CSP)
  workers.py       kedaluwarsa order + retry pengiriman
  migrate.py       Alembic programatik (menolak DB lama tanpa riwayat migrasi)
migrations/        Alembic (0001 skema awal)
scripts/           seed.py, check_bot.py
tests/             343 tes
```

## API ringkas

- `GET /health`
- `POST /webhooks/payments/{provider}`, `POST /webhooks/telegram`
- Admin (`Authorization: Bearer <ADMIN_API_TOKEN>`), awalan `/api/v1/admin/`: `stats`, `orders`, `orders/{id}/approve|refund|fulfill`, `payments/{id}/duplicate-refunded`, `products`, `products/{sku}/stock`, `service-requests`, `tickets`, `knowledge`, `users/{tg_id}/ban|anonymize`, `audit`, `ops/sweep`
- Mini app (`Authorization: tma <initData>`), awalan `/api/v1/miniapp/`: `me`, `products`, `orders`, `orders/{id}`, `orders/{id}/cancel|qr.png|invoice-link`, `checkin`, `leaderboard`

Semua error memakai amplop `{"error": {"code", "message", "details?"}}`; error tak terduga hanya mengembalikan `request_id`.

## Kasus tepi yang ditangani (dan diuji)

**Stok dan pesanan:** beli stok terakhir bersamaan (satu menang, juga di Postgres dengan `SKIP LOCKED`); harga selalu dibaca dari database; qty bool/float/negatif ditolak; dobel-tap checkout memakai ulang pesanan pending yang identik (stok tidak dipesan dua kali); batas pesanan pending per pengguna; kedaluwarsa melepas stok dan idempoten; pembatalan hanya oleh pemilik.

**Pembayaran:** webhook sama berkali-kali (idempoten, juga bersamaan); event berbeda untuk order yang sama (satu menang, sisanya ditandai refund); jumlah/mata uang tidak cocok (ditahan, tidak dikirim); bayar setelah kedaluwarsa (dipulihkan bila stok ada, jika tidak ditinjau + refund); bayar setelah dibatalkan; order tidak dikenal; tanda tangan salah, timestamp basi, body dimanipulasi; satu tagihan gateway per pesanan walau QR diminta berkali-kali atau bersamaan; gateway gagal membuat tagihan membatalkan pesanan dan melepas stok.

**Pengiriman:** tidak terkirim ganda walau worker bersamaan; retry dengan backoff lalu menyerah dan memberi tahu admin; pembeli memblokir bot; stok hilang; sewa kedaluwarsa setelah worker crash diambil alih; kegagalan refund provider tidak menandai refunded. Pembeli diberi tahu saat pembayaran masuk tinjauan, terdeteksi ganda, atau di-refund.

**Keamanan dan privasi:** token admin konstan-waktu + pembatasan percobaan gagal; `initData` Telegram divalidasi (HMAC termasuk field `signature`, umur, masa depan, duplikat kunci, bot); isolasi data antar pengguna; CSP ketat dan tanpa `innerHTML`; rahasia tidak muncul di repr/log/error; `mock` dilarang di produksi; Midtrans sandbox ditolak di produksi; penghapusan data pribadi (`/hapusdata` di bot, `users/{id}/anonymize` di API) menyisakan catatan pesanan tanpa identitas dan menolak bila masih ada pesanan berjalan.

**Lain-lain:** batas hari check-in memakai WIB; asisten AI hanya menjawab dari basis pengetahuan, hand-off ke tiket bila ragu, teks pengguna dinetralkan sebelum masuk prompt, jawaban yang membocorkan prompt dibuang, dan bila model gagal atau menolak (`refusal`) sistem turun ke jawaban dari basis pengetahuan; update Telegram ganda tidak diproses dua kali tetapi dicoba ulang jika pemrosesan gagal.

## Multi-instance (Redis)

Isi `REDIS_URL` agar pembatas laju dibagi antar instance dan formulir bot (FSM) bertahan setelah restart. Jika Redis tidak dapat dihubungi, pembatas laju turun ke pembatas lokal per proses dan mencatat peringatan.

## Asisten AI

Default memakai jawaban kutipan dari basis pengetahuan (tanpa API key). `AI_PROVIDER=anthropic` memakai SDK resmi `anthropic`; model default `claude-opus-5-5`. Model yang lebih murah (mis. `claude-haiku-5-5`) adalah keputusan biaya Anda; uji kualitas jawabannya dulu. Fallback server-side untuk penolakan tidak dipasang karena sistem sudah turun ke jawaban basis pengetahuan saat model menolak.

## Yang sudah dan belum terbukti

| Hal | Status |
|---|---|
| Seluruh suite di SQLite dan di Postgres 16 sungguhan (server tertanam) | teruji |
| Migrasi Alembic (naik, turun, tanpa selisih dengan model) di SQLite dan Postgres | teruji |
| Alur Telegram (bot) | teruji dengan sesi palsu, **belum dengan Telegram sungguhan**; jalankan `python -m scripts.check_bot` dan uji manual |
| Redis | teruji dengan fakeredis, **belum dengan server Redis asli** |
| Adaptor Midtrans | dibuat dari dokumentasi resmi dan diuji dengan transport HTTP tiruan, **belum dengan sandbox Midtrans**; format Basic auth dan host produksi tidak terbaca utuh di dokumentasi, cek sebelum live |
| Panggilan LLM | diuji dengan transport tiruan lewat SDK resmi; **belum dengan API key sungguhan** |
| Dockerfile dan compose | belum dijalankan |
| Pakasir | tidak ada adapter |

## Batasan teknis

- **Pengiriman bersifat "minimal sekali"**: jika proses mati tepat setelah pesan terkirim dan sebelum status tersimpan, pembeli bisa menerima pesan dua kali.
- **Midtrans tidak mengirim timestamp** pada notifikasi, jadi perlindungan replay bertumpu pada idempotensi `transaction_id:status` dan tanda tangan, bukan jendela waktu.
- **Refund** untuk gateway selain Stars dilakukan manual di dashboard gateway, lalu ditandai lewat `manual_done`.
- **Ban tidak bertahan setelah anonimisasi**: akun yang dianonimkan dibuat baru jika pengguna kembali. Anonimisasi mandiri ditolak untuk akun yang sedang diblokir.

## Dasbor admin web

Tersaji di `/admin` (nonaktifkan dengan `ADMIN_DASHBOARD=false`). Masuk dengan nilai `ADMIN_API_TOKEN`; server menukarnya dengan cookie sesi HttpOnly + SameSite=Strict (8 jam, CSRF + cek Origin). Halaman: Ringkasan, Pesanan (tinjau/setujui/refund), Pembeli (blokir, hapus data), Jasa, Tiket AI + basis pengetahuan, Produk + stok kunci, Audit.

Untuk melihat dengan data contoh (hanya dev):

    python -m app.run migrate && python -m app.run seed && python -m scripts.demo_data
    python -m app.run serve     # buka http://localhost:8000/admin/

Batas yang diketahui: logout hanya menghapus cookie (sesi stateless; cookie yang dicuri tetap berlaku sampai kedaluwarsa atau token diganti).

## Isi pelengkap

- **Sampul produk:** `/covers/{sku}.svg`, SVG dibuat dari kode (tanpa berkas gambar, tanpa lisensi, tanpa teks pengguna). Setiap produk punya `cover_url`.
- **Formulir jasa di mini app:** tab "Jasa" (aktif bila fitur `service_orders` menyala) memanggil `POST /api/v1/miniapp/service-requests`; admin mendapat notifikasi.
- **Landing page:** `/` (aset di `/site/`). Atur `PUBLIC_BOT_USERNAME` agar tombol mengarah ke bot Anda; nonaktifkan dengan `LANDING_PAGE=false`. Harga di halaman ini diambil dari analisis `founder/`; ubah di `app/landing/static/index.html`.

## Orkestrasi AI (NIM, Gemini, Groq)

`AI_PROVIDER=orchestrated` mencoba penyedia sesuai `AI_CHAIN` (bawaan `nim,gemini,groq`). Bila satu kena limit (429), galat server, timeout, atau kunci/model salah, penyedia itu dilewati sementara (cooldown mengikuti `Retry-After`, atau 60 detik; kunci/model salah 10 menit) dan permintaan lanjut ke berikutnya. Bila semuanya gagal, bot memakai kutipan basis pengetahuan seperti biasa. Penyedia tanpa kunci dilewati. Tiap model di `GROQ_MODELS` menjadi entri sendiri karena limit-nya terpisah.

Bawaan: NIM `nvidia/nemotron-3.5-lightning-30b-a3b`, Gemini `gemini-3.8-flash`, Groq `openai/gpt-oss-120b` lalu `qwen/qwen3-32b`. **Nama model belum diuji ke API sungguhan.** Jalankan `python -m scripts.check_ai` setelah mengisi kunci untuk memastikan tiap model terdaftar, lalu sesuaikan di `.env`.

## Persona asisten AI

Klien mengatur persona dari dasbor admin, menu **Persona AI**, tanpa menyentuh kode. Disusun dari `panduan-tuning-persona-ai.md`:

- **Gaya dasar**: Ramah, Ahli, atau Mesin (tiga arketipe di panduan), lalu bebas diubah menjadi kustom.
- **Identitas dan audiens**: nama, peran, siapa pelanggan, dan sapaan (Kak, Bapak/Ibu, Anda).
- **Gaya bicara**: formalitas, panjang jawaban, emoji, dan empat teknik humanisasi (variasi ritme, bahasa lisan wajar, analogi konkret, tawaran bantuan).
- **Pilihan kata**: kosakata disukai dan daftar frasa klise yang dilarang.
- **Batasan**: lingkup topik, kata pemicu serah terima ke admin (mis. "komplain", "bicara dengan admin"; dicocokkan per frasa utuh, dan AI tidak dipanggil), serta teks saat diteruskan.
- **Contoh jawaban ideal**: maksimal 3 pasang sebagai few-shot. AI hanya meniru nada, fakta tetap dari dokumen.
- **Uji coba** di halaman yang sama memakai draf yang sedang diubah, tanpa menyimpan dan tanpa membuat tiket. Instruksi yang dikirim ke AI bisa dilihat.

Pengamanan: aturan inti (jawab hanya dari konteks, balas `TIDAK_TAHU` bila tidak cukup, akui sebagai AI, jangan janji refund yang tidak tertulis, rahasiakan kode internal) selalu ditaruh **setelah** persona sehingga persona tidak bisa menimpanya. Teks persona dibersihkan dan tag dinetralkan. Pengingat persona singkat ditambahkan di akhir tiap pertanyaan untuk menahan *persona drift*. Endpoint: `GET/PUT /api/v1/admin/persona`, `POST /persona/reset`, `POST /persona/preview`. Tabel baru `persona_settings` (migrasi `0002`).

Batas: persona hanya berpengaruh bila `AI_PROVIDER` bukan `extractive`. Bot ini menjawab satu pertanyaan per giliran tanpa riwayat, jadi ringkasan memori dan sliding window dari panduan belum diterapkan. Pemicu "gagal paham dua kali berturut-turut" juga butuh riwayat dan belum ada.


## QRIS dinamis tanpa gateway (`qris_static`)

Untuk uji coba atau toko kecil: QRIS statis merchant (mis. GoPay Merchant) dijadikan dinamis per pesanan di `app/payments/qris_static.py`. Tag 01 menjadi `12`, nominal disisipkan di tag 54, CRC16 dihitung ulang, lalu dirender sebagai QR.

```
PAYMENT_PROVIDERS=qris_static,stars
QRIS_STATIC_PAYLOAD=000201...   # string hasil scan QR statis merchant (bukan gambar)
```

Aplikasi gagal start bila string tidak utuh, CRC salah, atau sudah memuat nominal.

**Tidak ada konfirmasi otomatis.** Tanpa gateway, bot tidak tahu pembeli sudah bayar. Admin mendapat notifikasi pesanan baru, mengecek mutasi di aplikasi merchant, lalu menandai lunas: `/bayar KODE` di bot, tombol "Tandai lunas (QRIS)" di dasbor, atau `POST /api/v1/admin/orders/{id}/mark-paid`. Hanya pesanan `pending` yang dibuat lewat `qris_static` yang bisa ditandai. Notifikasi ke admin: (1) saat pesanan dibuat, (2) saat pembeli menekan tombol "Saya sudah bayar", disertai tombol "Konfirmasi lunas" (jeda 3 menit per pesanan agar tidak spam). Klaim pembeli tidak mengubah status pesanan; hanya admin yang bisa mengonfirmasi. Bot **tidak bisa** mendeteksi QR dipindai atau uang masuk, karena QRIS statis tidak memberi sinyal apa pun. Nominal tidak unik per pesanan, jadi cocokkan mutasi dengan waktu dan nominal. Refund manual lewat aplikasi merchant. **Belum diuji dengan scan dan bayar sungguhan.**

## Superadmin (developer): file per paket

Peran terpisah dari admin toko. Developer menyimpan file serah-terima per paket (basic, pro, flagship) lalu mengirimnya ke klien. Paket lebih tinggi ikut berisi file paket di bawahnya (pro = basic + pro, flagship = semuanya).

```
SUPERADMIN_IDS=<ID Telegram developer>
SUPERADMIN_API_TOKEN=<acak, beda dari ADMIN_API_TOKEN, 24+ karakter di produksi>
```

Kosongkan keduanya untuk menonaktifkan fitur. Superadmin juga boleh memakai semua perintah admin.

**Lewat bot** (`/superhelp` menampilkan bantuan):
- Kirim file ke bot dengan keterangan `basic Judul file` (atau `pro` / `flagship`): file tersimpan ke paket itu.
- `/paketfile [paket]` daftar, `/hapusfile ID` hapus.
- `/kirimpaket ID_TELEGRAM|KODE_PESANAN paket` kirim ke klien (klien harus sudah menekan Start di bot).
- `/autopaket paket on|off` kirim otomatis saat pesanan produk `PAKET-*-DP` lunas (mati secara bawaan, paling banyak sekali per pesanan; DP 50% sudah dianggap lunas, jadi nyalakan hanya bila memang ingin file terkirim di DP).

**Lewat dasbor:** masuk di `/admin` dengan `SUPERADMIN_API_TOKEN`; menu **Paket & File** muncul hanya untuk superadmin. Di sana: tambah tautan, hapus file, kirim paket, atur pengiriman otomatis, dan lihat riwayat. File dokumen sendiri hanya bisa diunggah lewat bot (Telegram menyimpan file_id-nya); dasbor tidak menerima unggahan.

API: `/api/v1/admin/super/packages` (GET, `files` POST/DELETE, `auto` PUT, `send` POST) dengan `Authorization: Bearer <SUPERADMIN_API_TOKEN>` atau sesi dasbor superadmin. Tabel baru: `package_files`, `package_deliveries`, `package_settings` (migrasi `0003`).

## Mini app: profil dan kustomisasi

Tab **Profil**: nama, username, foto, status Premium, ID Telegram, bahasa, tanggal bergabung, jumlah pesanan, total belanja, poin, tombol pesanan saya, hubungi admin, ganti tema, tutup. Foto profil diambil dari `t.me` (CSP mini app mengizinkan gambar dari `https://t.me` saja); bila gagal tampil inisial. Katalog punya filter **Produk digital** dan **Jasa dan paket**. Pembeli QRIS manual punya tombol **Saya sudah bayar** di sheet pembayaran.

Yang bisa diubah klien tanpa menyentuh kode:
- Modul dan tier: `TIER` dan `FEATURE_*`.
- Merek: `STORE_NAME`, `STORE_TAGLINE`, `SUPPORT_USERNAME`.
- Persona asisten AI: dasbor, menu Persona AI.
- Produk, stok, harga, FAQ: dasbor.
- Metode bayar: `PAYMENT_PROVIDERS`.

Belum diuji: tampilan mini app dan halaman Paket & File di peramban/Telegram sungguhan (yang teruji: sintaks, endpoint, dan tes otomatis); pengiriman file ke Telegram sungguhan.

## Dasbor admin: ringkasan CRUD

| Data | Lihat | Tambah | Ubah | Hapus / batalkan |
|---|---|---|---|---|
| Pesanan | daftar, filter (termasuk **Menunggu konfirmasi**), detail | dibuat pembeli | **ACC** (tandai lunas), setujui tinjauan, refund, tandai selesai | **Batalkan** pesanan yang menunggu bayar (stok dilepas) |
| Produk | daftar, detail | form produk | form produk, aktif/nonaktif | **Hapus** (ditolak bila sudah pernah dipesan: nonaktifkan) |
| Stok kunci | ringkasan + daftar kunci (disamarkan) | tambah massal | n/a | hapus per kunci (hanya yang tersedia) |
| Basis pengetahuan AI | daftar, isi | dokumen baru | **ubah judul dan isi** | hapus |
| Persona AI | ya | n/a | simpan, reset, uji | n/a |
| Pembeli | daftar, cari | otomatis | blokir/buka | anonimkan (hapus data pribadi) |
| Jasa dan tiket | daftar, detail | dari pembeli | ubah status, jawab tiket | n/a |
| Paket dan file (superadmin) | ya | tautan, file via bot | saklar otomatis | hapus |
| Audit | ya | otomatis | tidak bisa diubah | n/a |

**ACC pembayaran QRIS manual:** pembeli menekan "Saya sudah bayar" lalu pesanan muncul di lonceng dan filter **Menunggu konfirmasi**. Admin cek mutasi merchant, lalu tekan **ACC** (di baris daftar pesanan, atau di panel detail), `/bayar KODE` di bot, atau tombol **Konfirmasi lunas** di notifikasi bot. Klaim pembeli disimpan di audit log (`payment.claimed`) sehingga bertahan walau server restart dan terlihat di perangkat lain.

`/health` dan halaman Ringkasan menampilkan **build** (7 huruf pertama commit dari `RAILWAY_GIT_COMMIT_SHA`) untuk memastikan versi yang berjalan di server adalah yang terbaru.
