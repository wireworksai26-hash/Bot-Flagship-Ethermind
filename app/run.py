"""Titik masuk.

    python -m app.run serve      # API + mini app + worker; bot lewat webhook bila PUBLIC_BASE_URL (https) diisi
    python -m app.run polling    # bot polling (dev) + API + worker dalam satu proses
    python -m app.run migrate    # terapkan migrasi database (juga otomatis sebelum serve/polling)
    python -m app.run seed       # isi data demo
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

import uvicorn

from app.config import ConfigError, load_settings
from app.main import RequestIdFilter, build_context, create_app

log = logging.getLogger("run")


def setup_logging(prod: bool) -> None:
    fmt = "%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s"
    logging.basicConfig(level=logging.INFO if prod else logging.DEBUG, format=fmt)
    for handler in logging.getLogger().handlers:
        handler.addFilter(RequestIdFilter())
    for noisy in ("aiosqlite", "httpx", "httpcore", "aiogram.event", "aiogram.dispatcher"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def check_sqlite_writable(url: str) -> None:
    """Gagal cepat dengan pesan jelas bila folder database SQLite tidak bisa ditulis (mis. volume milik root di Railway)."""
    if not url.startswith("sqlite") or ":memory:" in url or ":///" not in url:
        return
    target = Path(url.split(":///", 1)[1].split("?", 1)[0]).resolve()
    folder = target.parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(f"Folder database {folder} tidak bisa dibuat: {exc}") from None
    if not os.access(folder, os.W_OK | os.X_OK):
        uid = os.getuid() if hasattr(os, "getuid") else "?"
        raise ConfigError(
            f"Folder database {folder} tidak bisa ditulis oleh user proses (uid {uid}). "
            "Di Railway: set variabel RAILWAY_RUN_UID=0 dan pastikan mount path volume sama dengan folder ini (/srv/data)."
        )


def _build(settings):
    from app.bot.factory import build_bot, build_dispatcher
    from app.bot.notifier import TelegramNotifier

    if not settings.bot_token.get_secret_value():
        log.warning("BOT_TOKEN kosong: berjalan tanpa bot (hanya API dan mini app).")
        return build_context(settings), None, None
    bot = build_bot(settings)

    async def refund(tg_id: int, charge_id: str) -> None:
        await bot.refund_star_payment(user_id=tg_id, telegram_payment_charge_id=charge_id)

    ctx = build_context(settings, bot=bot, notifier=TelegramNotifier(bot, settings.admin_id_set), stars_refund=refund)
    dp = build_dispatcher(ctx)
    ctx.dispatcher = dp
    return ctx, bot, dp


async def _serve(settings, polling: bool) -> None:
    from app.migrate import upgrade_async

    await upgrade_async(settings.database_url)
    ctx, bot, dp = _build(settings)
    app = create_app(settings, ctx=ctx)
    config = uvicorn.Config(
        app, host=settings.host, port=settings.port, log_level="info", proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
    )
    server = uvicorn.Server(config)
    tasks = [asyncio.create_task(server.serve())]
    if bot is not None:
        from app.bot.factory import command_list

        await ctx.db.create_all()
        await bot.set_my_commands(command_list(ctx.features))
        if polling:
            await bot.delete_webhook(drop_pending_updates=False)
            tasks.append(asyncio.create_task(dp.start_polling(bot, handle_signals=False)))
        else:
            base = settings.public_base_url.rstrip("/")
            if not base.startswith("https://"):
                raise ConfigError("Mode webhook membutuhkan PUBLIC_BASE_URL berawalan https://")
            await bot.set_webhook(
                f"{base}/webhooks/telegram",
                secret_token=settings.telegram_webhook_secret.get_secret_value(),
                allowed_updates=dp.resolve_used_update_types(),
            )
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        server.should_exit = True
        for t in tasks:
            t.cancel()
        if bot is not None:
            await bot.session.close()


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    mode = argv[0] if argv else "serve"
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    setup_logging(settings.is_prod)
    try:
        check_sqlite_writable(settings.database_url)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    if mode == "migrate":
        from app.migrate import upgrade_async

        asyncio.run(upgrade_async(settings.database_url))
        print("Migrasi selesai.")
        return 0
    if mode == "seed":
        from scripts.seed import run as seed

        asyncio.run(seed(settings))
        return 0
    if mode not in ("serve", "polling"):
        print(__doc__)
        return 2
    asyncio.run(_serve(settings, polling=(mode == "polling")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
