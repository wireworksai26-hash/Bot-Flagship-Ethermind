from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.bot.common import parse_budget, reply
from app.context import AppContext
from app.errors import AppError, ValidationFailed
from app.security import WebAppUser
from app.services import service_requests as sr
from app.services.users import upsert_user
from app.util import format_idr

router = Router(name="service")


class Form(StatesGroup):
    category = State()
    title = State()
    details = State()
    budget = State()
    contact = State()
    confirm = State()


def _cancel_row() -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text="↩️ Batal", callback_data="svc:cancel")]


def _category_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, label in sr.CATEGORIES.items():
        kb.row(InlineKeyboardButton(text=label, callback_data=f"svc:cat:{key}"))
    kb.row(*_cancel_row())
    return kb.as_markup()


@router.message(Command("jasa"))
async def cmd_start_form(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(Form.category)
    await message.answer("🛠️ Jasa apa yang Anda butuhkan?", reply_markup=_category_kb())


@router.callback_query(F.data == "svc:new")
async def cb_start_form(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.clear()
    await state.set_state(Form.category)
    await reply(cb, "Jasa apa yang Anda butuhkan?", _category_kb())


@router.callback_query(F.data == "svc:cancel")
async def cb_cancel(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.answer("Dibatalkan")
    await reply(cb, "Pengisian dibatalkan. Ketik /menu untuk kembali.")


@router.callback_query(StateFilter(Form.category), F.data.startswith("svc:cat:"))
async def pick_category(cb: CallbackQuery, state: FSMContext) -> None:
    key = cb.data.split(":", 2)[2]
    if key not in sr.CATEGORIES:
        raise ValidationFailed("Kategori tidak dikenal")
    await state.update_data(category=key)
    await state.set_state(Form.title)
    await cb.answer()
    await reply(cb, f"Kategori: {sr.CATEGORIES[key]}\n\nTulis judul singkat kebutuhan Anda (3-120 karakter).")


async def _retry(message: Message, error: AppError) -> None:
    await message.answer(f"{error.message}\nCoba lagi, atau /batal untuk membatalkan.")


@router.message(StateFilter(Form.title), F.text)
async def got_title(message: Message, state: FSMContext) -> None:
    try:
        sr.validate_fields("lainnya", message.text, "x" * 10, None, "xxx")
    except ValidationFailed as exc:
        if exc.details and exc.details.get("field") == "title":
            return await _retry(message, exc)
    await state.update_data(title=message.text)
    await state.set_state(Form.details)
    await message.answer("📝 Jelaskan kebutuhan Anda selengkap mungkin (10-2000 karakter).")


@router.message(StateFilter(Form.details), F.text)
async def got_details(message: Message, state: FSMContext) -> None:
    try:
        sr.validate_fields("lainnya", "xxx", message.text, None, "xxx")
    except ValidationFailed as exc:
        if exc.details and exc.details.get("field") == "details":
            return await _retry(message, exc)
    await state.update_data(details=message.text)
    await state.set_state(Form.budget)
    await message.answer("💰 Perkiraan anggaran? Contoh: 1500000, 1,5jt, atau 750rb. Ketik 'lewati' jika belum ada.")


@router.message(StateFilter(Form.budget), F.text)
async def got_budget(message: Message, state: FSMContext) -> None:
    text = message.text.strip().lower()
    budget: int | None = None
    if text not in ("lewati", "skip", "-"):
        budget = parse_budget(text)
        if budget is None or not 0 < budget <= sr.MAX_BUDGET:
            return await _retry(message, ValidationFailed("Anggaran tidak terbaca."))
    await state.update_data(budget=budget)
    await state.set_state(Form.contact)
    await message.answer("📞 Kontak yang bisa dihubungi (username Telegram, email, atau nomor WhatsApp).")


@router.message(StateFilter(Form.contact), F.text)
async def got_contact(message: Message, state: FSMContext) -> None:
    try:
        sr.validate_fields("lainnya", "xxx", "x" * 10, None, message.text)
    except ValidationFailed as exc:
        if exc.details and exc.details.get("field") == "contact":
            return await _retry(message, exc)
    await state.update_data(contact=message.text)
    data = await state.get_data()
    await state.set_state(Form.confirm)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="📨 Kirim", callback_data="svc:send"), *_cancel_row())
    budget = format_idr(data["budget"]) if data.get("budget") else "belum ditentukan"
    await message.answer(
        f"Periksa permintaan Anda:\n\nKategori: {sr.CATEGORIES[data['category']]}\nJudul: {data['title']}\n"
        f"Anggaran: {budget}\nKontak: {data['contact']}\n\n{data['details']}",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(StateFilter(Form.confirm), F.data == "svc:send")
async def send(cb: CallbackQuery, ctx: AppContext, identity: WebAppUser, state: FSMContext) -> None:
    data = await state.get_data()
    async with ctx.db.begin() as s:
        user = await upsert_user(s, identity.tg_id, identity.username, identity.first_name)
        req = await sr.create_service_request(
            s, ctx.settings, user,
            category=data["category"], title=data["title"], details=data["details"],
            budget_idr=data.get("budget"), contact=data["contact"],
        )
        public_id, title = req.public_id, req.title
    await state.clear()
    await cb.answer("Terkirim")
    await reply(cb, f"Permintaan {public_id} terkirim. Admin akan menghubungi Anda lewat bot ini atau kontak yang Anda tulis.")
    await ctx.notifier.alert_admins(f"Permintaan jasa baru {public_id}: {title}")


@router.message(StateFilter(Form), ~F.text)
async def non_text(message: Message) -> None:
    await message.answer("Mohon kirim teks saja ya. Ketik /batal untuk membatalkan.")
