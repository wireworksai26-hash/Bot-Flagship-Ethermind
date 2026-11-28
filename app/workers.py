from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import delete

from app.clock import utcnow
from app.context import AppContext
from app.models import ProcessedUpdate
from app.services.delivery import run_pending_deliveries
from app.services.orders import expire_orders

log = logging.getLogger("worker")


async def run_once(ctx: AppContext) -> dict[str, int]:
    """Satu siklus pemeliharaan; aman dipanggil berulang dan dari banyak proses."""
    async with ctx.db.begin() as s:
        expired = await expire_orders(s)
        await s.execute(delete(ProcessedUpdate).where(ProcessedUpdate.created_at < utcnow() - timedelta(days=3)))
    delivered = await run_pending_deliveries(ctx.db, ctx.notifier, ctx.settings)
    return {"expired": expired, "delivered": delivered}


async def worker_loop(ctx: AppContext, stop: asyncio.Event) -> None:
    interval = ctx.settings.worker_interval_seconds
    while not stop.is_set():
        try:
            stats = await run_once(ctx)
            if any(stats.values()):
                log.info("worker %s", stats)
        except Exception:
            log.exception("Siklus worker gagal")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
