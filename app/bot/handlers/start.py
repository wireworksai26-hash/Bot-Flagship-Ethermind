from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.bot.common import reply
from app.context import AppContext
from app.security import WebAppUser
from app.services.privacy import anonymize_user

router = Router(name="start")


def main_menu(ctx: AppContext) -> InlineKeyboardMarkup:
    f = ctx.features
    kb = InlineKeyboardBuilder()
    if f.shop:
        kb.row(InlineKeyboardButton(text="🛍️ Katalog produk", callback_data="cat"))
        kb.row(InlineKeyboardButton(text="📦 Pesanan saya", callback_data="orders"))
    if f.service_orders:
        kb.row(InlineKeyboardButton(text="🛠️ Pesan jasa", callback_data="svc:new"))
    if f.ai:
        kb.row(InlineKeyboardButton(text="💬 Tanya asisten (ketik langsung)", callback_data="ai:start"))
    if f.loyalty:
        kb.row(
            InlineKeyboardButton(text="✅ Check-in harian", callback_data="checkin"),
            InlineKeyboardButton(text="🏆 Papan poin", callback_data="top"),
        )
    base = ctx.settings.public_base_url.rstrip("/")
    if f.miniapp and base.startswith("https://"):
        kb.row(InlineKeyboardButton(text="🚀 Buka Mini App", web_app=WebAppInfo(url=f"{base}/miniapp/")))
    return kb.as_markup()


def welcome_text(ctx: AppContext, name: str | None) -> str:
    hello = f"👋 Halo {name}!" if name else "👋 Halo!"
    chat = "💬 Anda juga bisa langsung mengetik pertanyaan apa saja, asisten akan menjawab tanpa perlu perintah. " if ctx.features.ai else ""
    return (
        f"{hello} Selamat datang di {ctx.settings.store_name} 🎉\n"
        f"{chat}Pilih menu di bawah 👇 Ketik /menu kapan saja untuk kembali ke sini, atau /batal untuk membatalkan isian."
    )


@router.message(CommandStart())
@router.message(Command("menu"))
async def cmd_start(message: Message, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    await message.answer(welcome_text(ctx, message.from_user.first_name if message.from_user else None), reply_markup=main_menu(ctx))


@router.message(Command("batal"))
async def cmd_cancel(message: Message, ctx: AppContext, state: FSMContext) -> None:
    current = await state.get_state()
    await state.clear()
    await message.answer("❌ Dibatalkan." if current else "Tidak ada yang perlu dibatalkan.", reply_markup=main_menu(ctx))


@router.message(Command("help"))
async def cmd_help(message: Message, ctx: AppContext) -> None:
    f = ctx.features
    lines = ["📋 Perintah yang tersedia:", "/menu - menu utama", "/batal - batalkan isian", "/hapusdata - hapus data pribadi saya"]
    if f.shop:
        lines += ["/katalog - lihat produk", "/pesanan - riwayat pesanan"]
    if f.service_orders:
        lines.append("/jasa - ajukan pesanan jasa")
    if f.ai:
        lines.append("Ketik pertanyaan apa saja untuk bertanya ke asisten (tidak perlu /tanya)")
    if f.loyalty:
        lines += ["/checkin - poin harian", "/poin - poin Anda", "/top - papan poin"]
    await message.answer("\n".join(lines))


@router.callback_query(F.data == "menu")
async def cb_menu(cb: CallbackQuery, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    await cb.answer()
    await reply(cb, "🏠 Menu utama:", main_menu(ctx), edit=True)


@router.message(Command("hapusdata"))
async def cmd_delete_data(message: Message) -> None:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="🗑️ Ya, hapus data saya", callback_data="pdp:yes"),
        InlineKeyboardButton(text="↩️ Batal", callback_data="menu"),
    )
    await message.answer(
        "Data pribadi Anda (nama, username, isi pertanyaan, kontak, dan poin) akan dihapus dan tidak bisa dikembalikan. "
        "Catatan pesanan dan pembayaran tetap disimpan tanpa identitas untuk pembukuan. Lanjutkan?",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "pdp:yes")
async def cb_delete_data(cb: CallbackQuery, ctx: AppContext, identity: WebAppUser) -> None:
    async with ctx.db.begin() as s:
        await anonymize_user(s, identity.tg_id, f"user:{identity.tg_id}", by_user=True)
    await cb.answer("Data dihapus")
    await reply(cb, "✅ Data pribadi Anda sudah dihapus. Terima kasih sudah memakai layanan kami 🙏")
