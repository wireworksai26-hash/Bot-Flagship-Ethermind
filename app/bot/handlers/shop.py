from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.api.routes_miniapp import render_qr_png
from app.bot.common import STATUS_LABEL, kind_emoji, local_time, order_summary, reply
from app.context import AppContext
from app.errors import NotFoundError, ValidationFailed
from app.models import Order, Product
from app.payments.registry import default_provider_for
from app.security import WebAppUser
from app.services import catalog
from app.services import orders as osvc
from app.services.checkout import start_checkout
from app.services.paid_claim import claim_paid
from app.services.payment_flow import process_confirmed_payment
from app.services.users import upsert_user
from app.states import OrderStatus, ProductKind
from app.util import format_idr, format_money
from sqlalchemy import select

log = logging.getLogger("bot.shop")
router = Router(name="shop")


def _back(cb_data: str = "menu", text: str = "⬅️ Kembali") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=cb_data)


async def catalog_view(ctx: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    async with ctx.db.session() as s:
        products = await catalog.list_products(s)
        stock = {p.id: await catalog.available_stock(s, p.id) for p in products if p.kind == ProductKind.KEY}
    kb = InlineKeyboardBuilder()
    if not products:
        kb.row(_back())
        return "😕 Belum ada produk yang dijual.", kb.as_markup()
    for p in products:
        price = format_idr(p.price_idr) if p.price_idr else f"{p.price_stars} Stars"
        habis = " (habis)" if p.kind == ProductKind.KEY and stock.get(p.id, 0) == 0 else ""
        kb.row(InlineKeyboardButton(text=f"{kind_emoji(p.kind)} {p.name} - {price}{habis}"[:60], callback_data=f"p:{p.id}:1"))
    kb.row(_back())
    return "🛍️ Pilih produk:", kb.as_markup()


async def product_view(ctx: AppContext, product_id: int, qty: int) -> tuple[str, InlineKeyboardMarkup]:
    async with ctx.db.session() as s:
        p = await s.get(Product, product_id)
        if p is None or not p.is_active:
            raise NotFoundError("Produk tidak tersedia")
        stock = await catalog.available_stock(s, p.id) if p.kind == ProductKind.KEY else None
    cap = p.max_per_order if stock is None else max(0, min(p.max_per_order, stock))
    qty = max(1, min(qty, max(cap, 1)))
    lines = [f"{kind_emoji(p.kind)} {p.name}", ""]
    if p.description:
        lines += [p.description, ""]
    if p.price_idr:
        lines.append(f"💵 Harga: {format_idr(p.price_idr)}")
    if p.price_stars:
        lines.append(f"⭐ Harga: {p.price_stars} Stars")
    if stock is not None:
        lines.append(f"📊 Stok tersedia: {stock}")
    lines.append(f"🔢 Jumlah: {qty}")
    kb = InlineKeyboardBuilder()
    if cap >= 1:
        kb.row(
            InlineKeyboardButton(text="-", callback_data=f"p:{p.id}:{max(1, qty - 1)}"),
            InlineKeyboardButton(text=str(qty), callback_data="noop"),
            InlineKeyboardButton(text="+", callback_data=f"p:{p.id}:{min(cap, qty + 1)}"),
        )
        providers = {c for pr in ctx.providers.values() for c in pr.currencies}
        if p.price_idr and "IDR" in providers:
            kb.row(InlineKeyboardButton(text=f"💳 Bayar QRIS {format_idr(p.price_idr * qty)}", callback_data=f"buy:{p.id}:{qty}:IDR"))
        if p.price_stars and "XTR" in providers:
            kb.row(InlineKeyboardButton(text=f"⭐ Bayar {p.price_stars * qty} Stars", callback_data=f"buy:{p.id}:{qty}:XTR"))
    else:
        lines.append("🚫 Stok habis.")
    kb.row(_back("cat", "⬅️ Kembali ke katalog"))
    return "\n".join(lines), kb.as_markup()


@router.message(Command("katalog"))
async def cmd_catalog(message: Message, ctx: AppContext) -> None:
    text, kb = await catalog_view(ctx)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "cat")
async def cb_catalog(cb: CallbackQuery, ctx: AppContext) -> None:
    await cb.answer()
    text, kb = await catalog_view(ctx)
    await reply(cb, text, kb, edit=True)


@router.callback_query(F.data == "noop")
async def cb_noop(cb: CallbackQuery) -> None:
    await cb.answer()


def _parts(data: str, n: int) -> list[str]:
    parts = data.split(":")
    if len(parts) != n:
        raise ValidationFailed("Tombol tidak valid")
    return parts


def _int(value: str) -> int:
    if not value.lstrip("-").isdigit() or len(value) > 9:
        raise ValidationFailed("Tombol tidak valid")
    return int(value)


@router.callback_query(F.data.startswith("p:"))
async def cb_product(cb: CallbackQuery, ctx: AppContext) -> None:
    _, pid, qty = _parts(cb.data, 3)
    await cb.answer()
    text, kb = await product_view(ctx, _int(pid), _int(qty))
    await reply(cb, text, kb, edit=True)


def order_kb(ctx: AppContext, order: Order) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="🔄 Cek status", callback_data=f"st:{order.public_id}"),
        InlineKeyboardButton(text="❌ Batalkan", callback_data=f"cx:{order.public_id}"),
    )
    idr = default_provider_for(ctx.providers, "IDR") if order.currency == "IDR" else None
    if idr is not None and idr.name == "qris_static":
        kb.row(InlineKeyboardButton(text="✅ Saya sudah bayar", callback_data=f"paid:{order.public_id}"))
    if not ctx.settings.is_prod and "mock" in ctx.providers and order.currency == "IDR":
        kb.row(InlineKeyboardButton(text="🧪 Simulasikan pembayaran (demo)", callback_data=f"sim:{order.public_id}"))
    kb.row(_back())
    return kb.as_markup()


@router.callback_query(F.data.startswith("buy:"))
async def cb_buy(cb: CallbackQuery, ctx: AppContext, identity: WebAppUser) -> None:
    _, pid, qty, currency = _parts(cb.data, 4)
    await cb.answer("Membuat pesanan...")
    async with ctx.db.session() as s:
        product = await s.get(Product, _int(pid))
    if product is None:
        raise NotFoundError("Produk tidak tersedia")
    result = await start_checkout(ctx, identity, [(product.sku, _int(qty))], currency)
    order, charge = result.order, result.charge
    chat_id = cb.message.chat.id
    until = local_time(order, ctx.settings.timezone)
    if currency == "XTR":
        await cb.bot.send_invoice(
            chat_id=chat_id,
            title=f"Pesanan {order.public_id}"[:32],
            description=" + ".join(f"{ln.name} x{ln.qty}" for ln in order.lines)[:255] or "Pesanan",
            payload=order.public_id,
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(label="Total", amount=order.total)],
        )
        await cb.message.answer(f"⭐ Bayar lewat tagihan di atas sebelum {until} WIB.", reply_markup=order_kb(ctx, order))
        return
    demo = "\n🧪 MODE DEMO: QR ini contoh, pembayaran disimulasikan." if charge.provider == "mock" else ""
    caption = f"{order_summary(order)}\n\n{charge.instructions}\nBerlaku sampai {until} WIB.{demo}"
    if charge.qr_payload:
        png = render_qr_png(charge.qr_payload)
        await cb.bot.send_photo(chat_id, BufferedInputFile(png, "qris.png"), caption=caption[:1000], reply_markup=order_kb(ctx, order))
    else:
        await cb.message.answer(caption, reply_markup=order_kb(ctx, order))


async def _own_order(ctx: AppContext, identity: WebAppUser, public_id: str) -> Order:
    async with ctx.db.begin() as s:
        user = await upsert_user(s, identity.tg_id, identity.username, identity.first_name)
        return await osvc.get_order(s, public_id, user=user)


@router.callback_query(F.data.startswith("st:"))
async def cb_status(cb: CallbackQuery, ctx: AppContext, identity: WebAppUser) -> None:
    _, pid = _parts(cb.data, 2)
    order = await _own_order(ctx, identity, pid)
    await cb.answer(f"Status: {STATUS_LABEL.get(order.status, order.status)}", show_alert=True)


@router.callback_query(F.data.startswith("cx:"))
async def cb_cancel(cb: CallbackQuery, ctx: AppContext, identity: WebAppUser) -> None:
    _, pid = _parts(cb.data, 2)
    async with ctx.db.begin() as s:
        user = await upsert_user(s, identity.tg_id, identity.username, identity.first_name)
        order = await osvc.cancel_order(s, pid, user)
    await cb.answer("Pesanan dibatalkan.")
    await cb.message.answer(f"❌ Pesanan {order.public_id} dibatalkan.")


@router.callback_query(F.data.startswith("paid:"))
async def cb_said_paid(cb: CallbackQuery, ctx: AppContext, identity: WebAppUser) -> None:
    """Pembeli menekan 'Saya sudah bayar' (QRIS statis): beri tahu admin agar mengecek mutasi. Tidak mengubah status pesanan."""
    _, pid = _parts(cb.data, 2)
    order = await _own_order(ctx, identity, pid)
    if order.status != OrderStatus.PENDING:
        await cb.answer(f"Status pesanan: {STATUS_LABEL.get(order.status, order.status)}", show_alert=True)
        return
    result = await claim_paid(
        ctx, order, tg_id=identity.tg_id, username=identity.username, first_name=identity.first_name, bot=cb.bot
    )
    messages = {
        "sent": "Admin diberi tahu. Pesanan diproses setelah pembayaran terkonfirmasi.",
        "cooldown": "Admin sudah diberi tahu. Mohon tunggu sebentar.",
        "failed": "Gagal menghubungi admin, coba lagi.",
    }
    await cb.answer(messages[result], show_alert=True)


@router.callback_query(F.data.startswith("sim:"))
async def cb_simulate(cb: CallbackQuery, ctx: AppContext, identity: WebAppUser) -> None:
    if ctx.settings.is_prod or "mock" not in ctx.providers:
        raise NotFoundError("Fitur demo tidak aktif")
    _, pid = _parts(cb.data, 2)
    order = await _own_order(ctx, identity, pid)
    await cb.answer("Memproses pembayaran demo...")
    await process_confirmed_payment(
        ctx, provider="mock", event_id=f"sim-{order.public_id}", order_public_id=order.public_id,
        amount=order.total, currency=order.currency, raw={"source": "bot_demo"},
    )


@router.message(Command("pesanan"))
@router.callback_query(F.data == "orders")
async def orders_list(event: Message | CallbackQuery, ctx: AppContext, identity: WebAppUser) -> None:
    if isinstance(event, CallbackQuery):
        await event.answer()
    async with ctx.db.begin() as s:
        user = await upsert_user(s, identity.tg_id, identity.username, identity.first_name)
        rows = await osvc.list_user_orders(s, user, 8)
    kb = InlineKeyboardBuilder()
    if not rows:
        kb.row(_back())
        await reply(event, "📭 Belum ada pesanan.", kb.as_markup())
        return
    for o in rows:
        kb.row(InlineKeyboardButton(text=f"{o.public_id} - {STATUS_LABEL.get(o.status, o.status)}"[:60], callback_data=f"o:{o.public_id}"))
    kb.row(_back())
    await reply(event, "📦 Pesanan terakhir Anda:", kb.as_markup())


@router.callback_query(F.data.startswith("o:"))
async def cb_order_detail(cb: CallbackQuery, ctx: AppContext, identity: WebAppUser) -> None:
    _, pid = _parts(cb.data, 2)
    order = await _own_order(ctx, identity, pid)
    await cb.answer()
    kb = InlineKeyboardBuilder()
    if order.status == OrderStatus.PENDING:
        kb.row(InlineKeyboardButton(text="❌ Batalkan", callback_data=f"cx:{order.public_id}"))
    kb.row(_back("orders", "Kembali"))
    await reply(cb, order_summary(order), kb.as_markup(), edit=True)


# --- Telegram Stars -------------------------------------------------------------------------


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery, ctx: AppContext) -> None:
    from app.clock import utcnow

    async with ctx.db.session() as s:
        order = await s.scalar(select(Order).where(Order.public_id == query.invoice_payload))
    problem = None
    if order is None:
        problem = "Pesanan tidak ditemukan."
    elif order.user.tg_id != query.from_user.id:
        problem = "Tagihan ini milik pengguna lain."
    elif order.status != OrderStatus.PENDING or order.expires_at <= utcnow():
        problem = "Pesanan sudah kedaluwarsa atau tidak lagi menunggu pembayaran."
    elif query.currency != "XTR" or query.total_amount != order.total or order.currency != "XTR":
        problem = "Jumlah tagihan tidak sesuai."
    await query.answer(ok=problem is None, error_message=problem)


@router.message(F.successful_payment)
async def successful_payment(message: Message, ctx: AppContext) -> None:
    sp = message.successful_payment
    result = await process_confirmed_payment(
        ctx,
        provider="stars",
        event_id=sp.telegram_payment_charge_id,
        order_public_id=sp.invoice_payload,
        amount=sp.total_amount,
        currency=sp.currency,
        raw={"provider_charge_id": sp.provider_payment_charge_id},
    )
    if result.deliver:
        await message.answer("Pembayaran diterima. Produk Anda sedang dikirim.")


__all__ = ["router", "format_money"]
