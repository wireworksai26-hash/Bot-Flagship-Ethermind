from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select

from app.bot.common import order_summary
from app.context import AppContext
from app.errors import ValidationFailed
from app.models import Order, Ticket
from app.services import ai as ai_svc
from app.services import orders as osvc
from app.services.admin_ops import approve_and_deliver, fulfill_order, mark_paid_manual, refund_order
from app.services.users import set_banned
from app.states import OrderStatus
from app.util import format_money
from app.workers import run_once


class IsAdmin(BaseFilter):
    async def __call__(self, message: Message, ctx: AppContext) -> bool:
        uid = message.from_user.id if message.from_user else None
        return uid is not None and (uid in ctx.settings.admin_id_set or uid in ctx.settings.superadmin_id_set)


router = Router(name="admin")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


def _arg(command: CommandObject, name: str) -> str:
    value = (command.args or "").strip().split(" ")[0]
    if not value:
        raise ValidationFailed(f"Format: /{command.command} {name}")
    return value


@router.message(Command("stats"))
async def stats(message: Message, ctx: AppContext) -> None:
    async with ctx.db.session() as s:
        rows = (await s.execute(select(Order.status, func.count(Order.id)).group_by(Order.status))).all()
        review = await s.scalar(select(func.count(Order.id)).where(Order.needs_refund.is_(True)))
        tickets = await s.scalar(select(func.count(Ticket.id)).where(Ticket.status == "open"))
    lines = ["📊 Ringkasan pesanan:"] + [f"- {st}: {n}" for st, n in sorted(rows)]
    lines += [f"Perlu refund/tinjauan: {review or 0}", f"Tiket terbuka: {tickets or 0}"]
    await message.answer("\n".join(lines))


@router.message(Command("order"))
async def show_order(message: Message, ctx: AppContext, command: CommandObject) -> None:
    async with ctx.db.session() as s:
        order = await osvc.get_order(s, _arg(command, "KODE"))
    extra = f"\nPembeli: {order.user.tg_id} @{order.user.username or '-'}"
    if order.review_reason:
        extra += f"\nCatatan: {order.review_reason}"
    if order.needs_refund:
        extra += "\nPERLU REFUND"
    await message.answer(order_summary(order) + extra)


@router.message(Command("approve"))
async def approve(message: Message, ctx: AppContext, command: CommandObject) -> None:
    order = await approve_and_deliver(ctx, _arg(command, "KODE"), actor=f"tg:{message.from_user.id}")
    await message.answer(f"✅ Disetujui. Status: {order.status}")


@router.message(Command("bayar"))
async def mark_paid(message: Message, ctx: AppContext, command: CommandObject) -> None:
    order = await mark_paid_manual(ctx, _arg(command, "KODE"), actor=f"tg:{message.from_user.id}")
    await message.answer(f"✅ Pesanan {order.public_id} ditandai lunas. Status: {order.status}")


@router.callback_query(F.data.startswith("apay:"))
async def cb_mark_paid(cb: CallbackQuery, ctx: AppContext) -> None:
    code = (cb.data or "").split(":", 1)[1][:32]
    order = await mark_paid_manual(ctx, code, actor=f"tg:{cb.from_user.id}")
    await cb.answer(f"{order.public_id}: {order.status}", show_alert=True)
    if cb.message is not None:
        await cb.message.edit_text(f"{cb.message.text}\n\nDikonfirmasi lunas oleh {cb.from_user.id}. Status: {order.status}")


@router.message(Command("refund"))
async def refund(message: Message, ctx: AppContext, command: CommandObject) -> None:
    parts = (command.args or "").split()
    if not parts:
        raise ValidationFailed("Format: /refund KODE [manual]")
    order = await refund_order(ctx, parts[0], manual_done=len(parts) > 1 and parts[1] == "manual", actor=f"tg:{message.from_user.id}")
    await message.answer(f"↩️ Pesanan {order.public_id} ditandai refund ({format_money(order.total, order.currency)}).")


@router.message(Command("fulfill"))
async def fulfill(message: Message, ctx: AppContext, command: CommandObject) -> None:
    order = await fulfill_order(ctx, _arg(command, "KODE"), actor=f"tg:{message.from_user.id}")
    await message.answer(f"📦 Pesanan {order.public_id} ditandai selesai.")


@router.message(Command("tiket"))
async def tickets(message: Message, ctx: AppContext) -> None:
    async with ctx.db.session() as s:
        rows = (await s.scalars(select(Ticket).where(Ticket.status == "open").order_by(Ticket.id).limit(10))).all()
    if not rows:
        await message.answer("Tidak ada tiket terbuka.")
        return
    await message.answer("\n\n".join(f"#{t.id} dari @{t.user.username or t.user.tg_id}\n{t.question[:300]}" for t in rows) + "\n\nJawab: /jawab ID teks")


@router.message(Command("jawab"))
async def answer(message: Message, ctx: AppContext, command: CommandObject) -> None:
    parts = (command.args or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[0].isdigit():
        raise ValidationFailed("Format: /jawab ID teks jawaban")
    async with ctx.db.begin() as s:
        t = await ai_svc.answer_ticket(s, int(parts[0]), parts[1])
        tg_id, question = t.user.tg_id, t.question
    try:
        await ctx.notifier.send_message(tg_id, f"Jawaban admin untuk pertanyaan Anda:\n\"{question[:200]}\"\n\n{parts[1]}")
        await message.answer("Jawaban terkirim ke pengguna.")
    except Exception:
        await message.answer("Jawaban tersimpan, tetapi gagal terkirim ke pengguna (mungkin memblokir bot).")


@router.message(Command("ban"))
async def ban(message: Message, ctx: AppContext, command: CommandObject) -> None:
    tg = _arg(command, "TG_ID")
    if not tg.isdigit():
        raise ValidationFailed("TG_ID harus angka")
    async with ctx.db.begin() as s:
        await set_banned(s, int(tg), True)
    await message.answer(f"Pengguna {tg} diblokir.")


@router.message(Command("unban"))
async def unban(message: Message, ctx: AppContext, command: CommandObject) -> None:
    tg = _arg(command, "TG_ID")
    if not tg.isdigit():
        raise ValidationFailed("TG_ID harus angka")
    async with ctx.db.begin() as s:
        await set_banned(s, int(tg), False)
    await message.answer(f"Blokir pengguna {tg} dibuka.")


@router.message(Command("sweep"))
async def sweep(message: Message, ctx: AppContext) -> None:
    stats = await run_once(ctx)
    await message.answer(f"Selesai. Kedaluwarsa: {stats['expired']}, terkirim: {stats['delivered']}.")


__all__ = ["router", "OrderStatus"]
