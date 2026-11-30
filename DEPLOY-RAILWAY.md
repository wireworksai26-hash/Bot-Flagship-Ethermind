# Deploy ke Railway (versi hemat)

Arsitektur: **satu service + satu volume**. Tanpa Postgres, tanpa Redis.

```
Telegram ──HTTPS──► Railway (1 container: API + bot webhook + mini app + admin + worker)
                          └── Volume /srv/data  (SQLite app.db, mode WAL)
```

Kenapa hemat:
- SQLite di volume cukup untuk satu toko kecil/menengah. Bot, API, dan worker sudah satu proses, jadi tidak butuh service lain.
- Redis opsional (hanya untuk multi-instance); `REDIS_URL` dikosongkan.
- `numReplicas = 1` wajib: SQLite tidak aman ditulis dua container.
- Pakai `AI_PROVIDER=extractive` (tanpa biaya API) atau rantai model gratis (`orchestrated`) bila perlu AI.

Biaya Railway dihitung dari pemakaian CPU/RAM/volume. Service ini idle hampir sepanjang waktu, jadi biasanya
di kisaran paket Hobby. Cek harga terbaru di railway.com/pricing.

## Langkah

1. **New Project → Deploy from GitHub repo** → pilih `Flagship-Ethermind-Bot`. Railway membaca `railway.toml` dan `Dockerfile`.
2. **Tambah Volume** pada service: mount path `/srv/data`.
3. **Settings → Networking → Generate Domain** (dapat `xxx.up.railway.app`).
4. **Variables** (tab Variables, Raw Editor):

```
APP_ENV=prod
TIER=flagship
BOT_TOKEN=<dari BotFather>
ADMIN_IDS=<ID Telegram Anda>
TELEGRAM_WEBHOOK_SECRET=<acak, 16+ karakter, A-Z a-z 0-9 _ ->
ADMIN_API_TOKEN=<acak, 24+ karakter>
PAYMENT_HMAC_SECRET=<acak, 24+ karakter>
PAYMENT_PROVIDERS=qris_static,stars
PORT=8000
PUBLIC_BASE_URL=https://${{RAILWAY_PUBLIC_DOMAIN}}
DATABASE_URL=sqlite+aiosqlite:///./data/app.db
FORWARDED_ALLOW_IPS=*
RAILWAY_RUN_UID=0
AI_PROVIDER=extractive
QRIS_STATIC_PAYLOAD=<string QRIS statis merchant, diawali 000201>
SUPERADMIN_IDS=<ID Telegram developer>
SUPERADMIN_API_TOKEN=<acak, 24+ karakter, beda dari ADMIN_API_TOKEN>
STORE_NAME=Ethermind
SUPPORT_USERNAME=<username admin tanpa @>
```

Catatan variabel:
- `RAILWAY_RUN_UID=0`: volume Railway dimiliki root, sedangkan image berjalan sebagai user `app`; tanpa ini SQLite gagal menulis.
- `FORWARDED_ALLOW_IPS=*`: aman di Railway karena container hanya bisa dijangkau lewat proxy mereka. Jangan pakai `*` di tempat lain.
- `PORT=8000`: isi eksplisit, dan pakai port yang sama (8000) saat Generate Domain. Tanpa ini Railway bisa memberi port acak dan domain menghasilkan 502. `HOST` sudah `0.0.0.0` dari Dockerfile; jangan diisi.
- `PAYMENT_PROVIDERS`: `mock` ditolak di produksi. Pakai `stars`, atau tambah `midtrans` (isi `MIDTRANS_SERVER_KEY`, `MIDTRANS_BASE_URL=https://api.midtrans.com`).
- Untuk AI gratis: `AI_PROVIDER=orchestrated` + `GROQ_API_KEY`/`GEMINI_API_KEY`/`NIM_API_KEY`.

5. Deploy. Log harus menunjukkan migrasi jalan lalu webhook terdaftar. Cek `https://<domain>/health` dan buka `/admin/` (masuk dengan `ADMIN_API_TOKEN`).
6. Daftarkan domain di BotFather untuk mini app (`/setdomain` / Menu Button).

## Jangan lakukan (supaya tetap hemat dan aman)

- Jangan menaikkan replika di atas 1.
- Jangan aktifkan "Serverless/App Sleeping": worker kedaluwarsa order dan retry pengiriman ikut berhenti.
- Jangan seed data demo di produksi.

## Backup

Volume bukan backup. Unduh `app.db` berkala (Railway CLI: `railway run` / `railway ssh`), atau pindah ke Postgres Railway
bila data mulai penting: tambah plugin Postgres, set `DATABASE_URL=postgresql+asyncpg://...` (pakai variabel
`${{Postgres.DATABASE_URL}}` dengan awalan driver diganti `postgresql+asyncpg://`). Migrasi Alembic jalan otomatis.

## Belum terbukti

Dockerfile dan konfigurasi ini belum dijalankan di Railway oleh pembuatnya. Build pertama bisa butuh penyesuaian kecil.
