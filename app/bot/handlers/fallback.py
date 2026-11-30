from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.types import Message

from app.bot.handlers.ai import respond
from app.bot.handlers.start import main_menu
from app.context import AppContext
from app.security import WebAppUser

router = Router(name="fallback")


@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def free_text(message: Message, ctx: AppContext, identity: WebAppUser) -> None:
    """Teks bebas di luar alur: jika asisten aktif, perlakukan sebagai pertanyaan; jika tidak, tampilkan menu."""
    if ctx.features.ai and len((message.text or "").strip()) >= 3:
        await respond(message, ctx, identity)
        return
    await message.answer("👇 Pilih menu di bawah ya.", reply_markup=main_menu(ctx))


@router.message(StateFilter(None), F.text.startswith("/"))
async def unknown_command(message: Message, ctx: AppContext) -> None:
    await message.answer("🤔 Perintah tidak dikenal. Ketik /help untuk daftar perintah.", reply_markup=main_menu(ctx))
