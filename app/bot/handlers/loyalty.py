from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from app.bot.common import reply
from app.context import AppContext
from app.security import WebAppUser
from app.services import loyalty
from app.services.users import upsert_user

router = Router(name="loyalty")


@router.message(Command("checkin"))
@router.callback_query(F.data == "checkin")
async def do_checkin(event: Message | CallbackQuery, ctx: AppContext, identity: WebAppUser) -> None:
    if isinstance(event, CallbackQuery):
        await event.answer()
    async with ctx.db.begin() as s:
        user = await upsert_user(s, identity.tg_id, identity.username, identity.first_name)
        res = await loyalty.checkin(s, ctx.settings, user)
    if res.already:
        await reply(event, f"Anda sudah check-in hari ini. Total poin: {res.total}. Kembali lagi besok.")
    else:
        await reply(event, f"Check-in berhasil, +{res.awarded} poin. Total poin: {res.total}.")


@router.message(Command("poin"))
async def my_points(message: Message, ctx: AppContext, identity: WebAppUser) -> None:
    async with ctx.db.begin() as s:
        user = await upsert_user(s, identity.tg_id, identity.username, identity.first_name)
        total = await loyalty.total_points(s, user)
    await message.answer(f"⭐ Poin Anda: {total}")


@router.message(Command("top"))
@router.callback_query(F.data == "top")
async def top(event: Message | CallbackQuery, ctx: AppContext) -> None:
    if isinstance(event, CallbackQuery):
        await event.answer()
    async with ctx.db.session() as s:
        board = await loyalty.leaderboard(s, 10)
    if not board:
        await reply(event, "Belum ada poin. Jadilah yang pertama check-in!")
        return
    await reply(event, "Papan poin:\n" + "\n".join(f"{i}. {name} - {pts}" for i, (name, pts) in enumerate(board, 1)))
