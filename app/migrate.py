from __future__ import annotations

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from app.db import Database

ROOT = Path(__file__).resolve().parent.parent


class LegacyDatabaseError(RuntimeError):
    pass


def alembic_config(url: str | None = None) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    if url:
        cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


async def _unversioned_tables_exist(url: str) -> bool:
    db = Database(url)
    try:
        async with db.engine.connect() as conn:
            names = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        return "users" in names and "alembic_version" not in names
    finally:
        await db.dispose()


def _upgrade(url: str | None, revision: str) -> None:
    command.upgrade(alembic_config(url), revision)


async def upgrade_async(url: str, revision: str = "head") -> None:
    """Jalankan migrasi tanpa memblokir event loop. Menolak database yang dibuat tanpa riwayat migrasi."""
    if await _unversioned_tables_exist(url):
        raise LegacyDatabaseError(
            "Database sudah berisi tabel tanpa riwayat migrasi (dibuat dengan create_all). "
            "Hapus database dev, atau jalankan `alembic stamp head` bila Anda yakin skemanya sudah sama."
        )
    await asyncio.to_thread(_upgrade, url, revision)
