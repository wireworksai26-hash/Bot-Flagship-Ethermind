from __future__ import annotations

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.storage.base import DefaultKeyBuilder
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import BotCommand

from app.bot.handlers import admin, ai, fallback, loyalty, service, shop, start, superadmin
from app.bot.middlewares import ContextMiddleware, ErrorMiddleware
from app.config import Features, Settings
from app.context import AppContext


def build_bot(settings: Settings, session=None) -> Bot:
    token = settings.bot_token.get_secret_value()
    return Bot(token=token, default=DefaultBotProperties(link_preview_is_disabled=True), session=session)


def _attach(dp: Dispatcher, router) -> None:
    # Router aiogram adalah singleton per modul dan tidak punya API publik untuk dilepas.
    # Saat satu proses membuat lebih dari satu Dispatcher (tes, reload), lepas induk lamanya dulu.
    if router.parent_router is not None:
        router._parent_router = None
    dp.include_router(router)


def build_dispatcher(ctx: AppContext) -> Dispatcher:
    redis = ctx.extras.get("redis")
    storage = RedisStorage(redis=redis, key_builder=DefaultKeyBuilder(prefix="fsm"), state_ttl=86400, data_ttl=86400) if redis is not None else MemoryStorage()
    dp = Dispatcher(storage=storage, ctx=ctx)
    dp.update.outer_middleware(ErrorMiddleware())
    dp.update.outer_middleware(ContextMiddleware(ctx))
    f = ctx.features
    _attach(dp, superadmin.router)
    _attach(dp, admin.router)
    _attach(dp, start.router)
    if f.shop:
        _attach(dp, shop.router)
    if f.service_orders:
        _attach(dp, service.router)
    if f.ai:
        _attach(dp, ai.router)
    if f.loyalty:
        _attach(dp, loyalty.router)
    _attach(dp, fallback.router)
    return dp


def command_list(features: Features) -> list[BotCommand]:
    cmds = [BotCommand(command="menu", description="Menu utama"), BotCommand(command="help", description="Bantuan")]
    if features.shop:
        cmds += [BotCommand(command="katalog", description="Lihat produk"), BotCommand(command="pesanan", description="Pesanan saya")]
    if features.service_orders:
        cmds.append(BotCommand(command="jasa", description="Ajukan pesanan jasa"))
    if features.ai:
        cmds.append(BotCommand(command="tanya", description="Tanya asisten"))
    if features.loyalty:
        cmds += [BotCommand(command="checkin", description="Poin harian"), BotCommand(command="top", description="Papan poin")]
    cmds.append(BotCommand(command="batal", description="Batalkan isian"))
    return cmds
