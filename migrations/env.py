"""Alembic async env. URL database diambil dari (berurutan): opsi `sqlalchemy.url` di config,
variabel lingkungan ALEMBIC_URL, lalu DATABASE_URL pada konfigurasi aplikasi."""
import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app import models  # noqa: F401  (mendaftarkan semua tabel ke metadata)
from app.db import Base, UTCDateTime

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _url() -> str:
    url = config.get_main_option("sqlalchemy.url") or os.environ.get("ALEMBIC_URL")
    if url:
        return url
    from app.config import load_settings

    return load_settings().database_url


def render_item(type_, obj, autogen_context):
    """Migrasi harus mandiri: UTCDateTime hanyalah DateTime di sisi DDL."""
    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "sa.DateTime()"
    return False


def _configure(**kw) -> None:
    url = kw.get("url") or (kw["connection"].engine.url.render_as_string(hide_password=False) if "connection" in kw else "")
    context.configure(target_metadata=target_metadata, compare_type=True, render_item=render_item, render_as_batch=url.startswith("sqlite"), **kw)


def run_migrations_offline() -> None:
    _configure(url=_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    engine = create_async_engine(_url(), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
