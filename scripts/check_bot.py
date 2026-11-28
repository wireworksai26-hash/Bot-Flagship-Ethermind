"""Pemeriksaan siap-rilis terhadap Telegram sungguhan. Tidak mengirim pesan ke siapa pun.

    python -m scripts.check_bot

Memeriksa: token valid (getMe), webhook terpasang sesuai PUBLIC_BASE_URL, admin dapat dijangkau (getChat),
daftar perintah bot, /health publik, dan halaman mini app beserta CSP-nya.
"""
from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from typing import Awaitable, Callable

from app.config import Settings, load_settings


@dataclass
class Check:
    ok: bool
    name: str
    detail: str


HttpGet = Callable[[str], Awaitable[tuple[int, dict[str, str], str]]]


async def default_http_get(url: str) -> tuple[int, dict[str, str], str]:
    import httpx

    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        r = await client.get(url)
        return r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.text[:2000]


async def run_checks(settings: Settings, bot, *, http_get: HttpGet = default_http_get) -> list[Check]:
    out: list[Check] = []
    if not settings.bot_token.get_secret_value():
        return [Check(False, "BOT_TOKEN", "belum diisi")]

    try:
        me = await bot.get_me()
        out.append(Check(True, "Token bot", f"valid, @{me.username}"))
    except Exception as exc:
        return [Check(False, "Token bot", f"ditolak Telegram ({type(exc).__name__})")]

    base = settings.public_base_url.rstrip("/")
    expected_webhook = f"{base}/webhooks/telegram" if base else ""
    try:
        info = await bot.get_webhook_info()
        if expected_webhook:
            ok = info.url == expected_webhook
            out.append(Check(ok, "Webhook", f"terpasang di {info.url or '(kosong)'}" + ("" if ok else f", seharusnya {expected_webhook}")))
            if info.last_error_message:
                out.append(Check(False, "Webhook error terakhir", info.last_error_message[:160]))
            if info.pending_update_count and info.pending_update_count > 50:
                out.append(Check(False, "Antrean update", f"{info.pending_update_count} update tertahan"))
        else:
            out.append(Check(not info.url, "Webhook", "mode polling: webhook sebaiknya kosong" if not info.url else f"webhook aktif di {info.url} padahal PUBLIC_BASE_URL kosong"))
    except Exception as exc:
        out.append(Check(False, "Webhook", f"gagal membaca ({type(exc).__name__})"))

    if not settings.admin_id_set:
        out.append(Check(False, "Admin", "ADMIN_IDS kosong: tidak ada yang menerima peringatan"))
    for admin_id in sorted(settings.admin_id_set):
        try:
            await bot.get_chat(admin_id)
            out.append(Check(True, f"Admin {admin_id}", "dapat dijangkau"))
        except Exception as exc:
            out.append(Check(False, f"Admin {admin_id}", f"tidak dapat dijangkau ({type(exc).__name__}); minta admin menekan /start di bot"))

    try:
        commands = await bot.get_my_commands()
        out.append(Check(bool(commands), "Perintah bot", f"{len(commands)} perintah terdaftar"))
    except Exception as exc:
        out.append(Check(False, "Perintah bot", f"gagal membaca ({type(exc).__name__})"))

    if base:
        try:
            status, _, body = await http_get(f"{base}/health")
            out.append(Check(status == 200 and '"ok"' in body, "GET /health", f"HTTP {status}"))
        except Exception as exc:
            out.append(Check(False, "GET /health", f"tidak terjangkau ({type(exc).__name__})"))
        if settings.features.miniapp:
            try:
                status, headers, _ = await http_get(f"{base}/miniapp/")
                csp = headers.get("content-security-policy", "")
                out.append(Check(status == 200 and "default-src 'self'" in csp, "Mini app", f"HTTP {status}, CSP {'ada' if csp else 'TIDAK ADA'}"))
            except Exception as exc:
                out.append(Check(False, "Mini app", f"tidak terjangkau ({type(exc).__name__})"))
    else:
        out.append(Check(False, "PUBLIC_BASE_URL", "kosong: webhook dan tombol Mini App tidak bisa dipakai"))
    return out


def render(checks: list[Check]) -> str:
    lines = [f"[{'OK ' if c.ok else 'GAGAL'}] {c.name}: {c.detail}" for c in checks]
    failed = sum(not c.ok for c in checks)
    lines.append("")
    lines.append("Semua pemeriksaan lolos." if not failed else f"{failed} pemeriksaan gagal.")
    return "\n".join(lines)


async def _main() -> int:
    from app.bot.factory import build_bot

    settings = load_settings()
    if not settings.bot_token.get_secret_value():
        print(render([Check(False, "BOT_TOKEN", "belum diisi di .env")]))
        return 1
    bot = build_bot(settings)
    try:
        checks = await run_checks(settings, bot)
    finally:
        await bot.session.close()
    print(render(checks))
    return 0 if all(c.ok for c in checks) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
