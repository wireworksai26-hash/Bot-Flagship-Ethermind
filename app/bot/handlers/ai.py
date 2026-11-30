from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.bot.common import reply
from app.context import AppContext
from app.security import WebAppUser
from app.services.ai import Action, answer_question
from app.services.users import upsert_user

router = Router(name="ai")


class Chat(StatesGroup):
    asking = State()


def _done_kb():
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="✅ Selesai", callback_data="ai:stop"))
    return kb.as_markup()


@router.message(Command("tanya"))
async def cmd_ask(message: Message, state: FSMContext) -> None:
    await state.set_state(Chat.asking)
    await message.answer("💬 Silakan tulis pertanyaan Anda. Jika saya tidak yakin, pertanyaan diteruskan ke admin.", reply_markup=_done_kb())


@router.callback_query(F.data == "ai:start")
async def cb_start(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.set_state(Chat.asking)
    await reply(cb, "💬 Silakan tulis pertanyaan Anda. Jika saya tidak yakin, pertanyaan diteruskan ke admin.", _done_kb())


@router.callback_query(F.data == "ai:stop")
async def cb_stop(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.answer("Selesai")
    await reply(cb, "👋 Sesi tanya jawab selesai. Ketik /menu untuk kembali.")


SHOP_CALLBACKS = ("p:", "cat", "orders")


def actions_markup(ctx: AppContext, actions: list[Action]) -> InlineKeyboardMarkup | None:
    """Ubah tombol jawaban asisten menjadi keyboard. Tombol yang fiturnya mati atau tidak bisa dipakai dilewati."""
    base = ctx.settings.public_base_url.rstrip("/")
    web_ok = ctx.features.miniapp and base.startswith("https://")
    kb = InlineKeyboardBuilder()
    for a in actions:
        if a.kind == "web":
            if web_ok:
                kb.row(InlineKeyboardButton(text=a.text, web_app=WebAppInfo(url=f"{base}/miniapp/")))
        elif a.kind == "cb" and a.data and (ctx.features.shop or not a.data.startswith(SHOP_CALLBACKS)):
            kb.row(InlineKeyboardButton(text=a.text, callback_data=a.data))
    return kb.as_markup() if kb.export() else None


async def respond(message: Message, ctx: AppContext, identity: WebAppUser) -> None:
    try:
        await message.bot.send_chat_action(message.chat.id, "typing")
    except Exception:  # indikator mengetik hanya pemanis
        pass
    async with ctx.db.begin() as s:
        user = await upsert_user(s, identity.tg_id, identity.username, identity.first_name)
        result = await answer_question(s, ctx.settings, user, message.text or "", llm=ctx.llm)
        ticket_id = result.ticket_id
    await message.answer(result.text, reply_markup=actions_markup(ctx, result.actions))
    if result.handoff and ticket_id:
        await ctx.notifier.alert_admins(f"🔔 Pertanyaan baru tiket #{ticket_id} dari @{identity.username or identity.tg_id}. Jawab dengan /jawab {ticket_id} <teks>")


@router.message(StateFilter(Chat.asking), F.text, ~F.text.startswith("/"))
async def on_question(message: Message, ctx: AppContext, identity: WebAppUser) -> None:
    await respond(message, ctx, identity)
