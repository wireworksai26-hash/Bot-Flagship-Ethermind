import asyncio

import fakeredis
import httpx
import pytest
from asgi_lifespan import LifespanManager
from sqlalchemy import select

from app.config import ConfigError, load_settings
from app.errors import RateLimited
from app.bot.factory import build_dispatcher
from app.main import build_context, create_app
from app.models import ServiceRequest
from app.security import RedisRateLimiter
from tests.botkit import FakeSession, cb_update, make_bot, msg_update
from tests.test_api import tma


def fake_redis():
    return fakeredis.FakeAsyncRedis()


async def test_limiter_counts_and_expires_window():
    r = fake_redis()
    rl = RedisRateLimiter(r, limit=3, window_seconds=60)
    for _ in range(3):
        await rl.acheck("k")
    with pytest.raises(RateLimited) as exc:
        await rl.acheck("k")
    assert 1 <= exc.value.details["retry_after"] <= 60
    await rl.acheck("other")
    await r.expire("rl:k", 1)
    await asyncio.sleep(1.2)
    await rl.acheck("k")


async def test_limiter_is_shared_between_instances():
    r = fake_redis()
    a, b = RedisRateLimiter(r, 2, 60), RedisRateLimiter(r, 2, 60)
    await a.acheck("user")
    await b.acheck("user")
    with pytest.raises(RateLimited):
        await a.acheck("user")


async def test_limiter_heals_key_without_ttl():
    r = fake_redis()
    await r.set("rl:stuck", 100)
    assert await r.ttl("rl:stuck") == -1
    rl = RedisRateLimiter(r, 5, 30)
    with pytest.raises(RateLimited):
        await rl.acheck("stuck")
    assert 0 < await r.ttl("rl:stuck") <= 30


class BrokenRedis:
    async def incr(self, *a):
        raise ConnectionError("redis down")


async def test_limiter_falls_back_to_local_when_redis_is_down():
    rl = RedisRateLimiter(BrokenRedis(), limit=2, window_seconds=60)
    await rl.acheck("u")
    await rl.acheck("u")
    with pytest.raises(RateLimited):
        await rl.acheck("u")


def test_redis_url_validation():
    assert load_settings(_env_file=None, redis_url="redis://localhost:6379/0").redis_url
    with pytest.raises(ConfigError):
        load_settings(_env_file=None, redis_url="http://localhost")


async def test_context_uses_redis_for_limiters_and_closes_it(db, settings, notifier, seeded):
    r = fake_redis()
    ctx = build_context(settings, db=db, notifier=notifier, redis=r)
    assert isinstance(ctx.limiter, RedisRateLimiter) and isinstance(ctx.auth_fail_limiter, RedisRateLimiter)
    app = create_app(settings, ctx=ctx, run_workers=False)
    async with LifespanManager(app) as mgr:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mgr.app), base_url="http://t") as c:
            for _ in range(3):
                assert (await c.get("/api/v1/miniapp/me", headers=tma())).status_code == 200
            assert await r.keys("rl:user:*")
            for i in range(11):
                last = await c.get("/api/v1/admin/stats", headers={"Authorization": f"Bearer x{i}"})
            assert last.status_code == 429


async def test_bot_form_state_survives_dispatcher_restart(db, settings, notifier, seeded):
    r = fake_redis()
    ctx = build_context(settings, db=db, notifier=notifier, redis=r)
    session = FakeSession()
    bot = make_bot(session)
    dp1 = build_dispatcher(ctx)
    for step in (cb_update(1001, "svc:new", bot), cb_update(1001, "svc:cat:setup_bot", bot), msg_update(1001, "Bot toko e-book", bot)):
        await dp1.feed_update(bot, step)
    await dp1.storage.close()

    ctx2 = build_context(settings, db=db, notifier=notifier, redis=r)
    dp2 = build_dispatcher(ctx2)
    for step in (
        msg_update(1001, "Saya perlu bot untuk menjual e-book dengan QRIS dan dashboard.", bot),
        msg_update(1001, "lewati", bot),
        msg_update(1001, "@budi", bot),
        cb_update(1001, "svc:send", bot),
    ):
        await dp2.feed_update(bot, step)
    async with db.session() as s:
        req = await s.scalar(select(ServiceRequest))
    assert req is not None and req.title == "Bot toko e-book" and req.contact == "@budi"


async def test_memory_storage_used_without_redis(db, settings, notifier):
    from aiogram.fsm.storage.memory import MemoryStorage

    dp = build_dispatcher(build_context(settings, db=db, notifier=notifier))
    assert isinstance(dp.storage, MemoryStorage)
