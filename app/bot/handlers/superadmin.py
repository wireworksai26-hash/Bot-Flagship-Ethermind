"""Perintah superadmin (developer): kelola file paket dan kirim ke klien.

Upload: kirim file ke bot dengan keterangan (caption) "<paket> <judul>", mis. "basic Panduan Instalasi".
"""
from __future__ import annotations

import re

from aiogram import F, Router
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.types import CallbackQuery, Message

from app.context import AppContext
from app.errors import ValidationFailed
from app.services import orders as osvc
from app.services import packages as pk

router = Router(name="superadmin")

_CAPTION = re.compile(r"^\s*(?:/paket\s+)?(basic|pro|flagship)\b\s*(.*)$", re.IGNORECASE | re.DOTALL)

HELP = (
    "Perintah superadmin:\n"
    "- Kirim file dengan keterangan \"basic Judul file\" (atau pro / flagship) untuk menyimpannya ke paket itu\n"
    "- /paketfile [paket]: daftar file paket\n"
    "- /hapusfile ID: hapus file paket\n"
    "- /kirimpaket ID_TELEGRAM|KODE_PESANAN paket: kirim paket ke klien\n"
    "- /autopaket [paket on|off]: lihat atau ubah pengiriman otomatis saat pesanan paket lunas\n"
    "Paket pro berisi file basic + pro; flagship berisi semuanya."
)


class IsSuperAdmin(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery, ctx: AppContext) -> bool:
        user = event.from_user
        return bool(user and user.id in ctx.settings.superadmin_id_set)


router.message.filter(IsSuperAdmin())
router.callback_query.filter(IsSuperAdmin())


def _args(command: CommandObject) -> list[str]:
    return (command.args or "").split()


@router.message(Command("superhelp"))
async def superhelp(message: Message) -> None:
    await message.answer(HELP)


@router.message(F.document & F.caption.regexp(_CAPTION))
async def upload_file(message: Message, ctx: AppContext) -> None:
    m = _CAPTION.match(message.caption or "")
    tier, title = m.group(1).lower(), m.group(2).strip() or (message.document.file_name or "")
    async with ctx.db.begin() as s:
        row = await pk.add_file(s, tier=tier, title=title, kind="file", ref=message.document.file_id, actor=f"tg:{message.from_user.id}")
        rid = row.id
    await message.answer(f"Tersimpan di paket {tier}: #{rid} {title}")


@router.message(F.document)
async def upload_without_tier(message: Message) -> None:
    await message.answer("Tambahkan keterangan paket pada file, mis. \"basic Panduan Instalasi\" (basic, pro, atau flagship).")


@router.message(Command("paketfile"))
async def list_package_files(message: Message, ctx: AppContext, command: CommandObject) -> None:
    args = _args(command)
    async with ctx.db.session() as s:
        files = await pk.list_files(s, args[0] if args else None)
        auto = await pk.auto_settings(s)
    if not files:
        await message.answer("Belum ada file paket. Kirim file dengan keterangan \"basic Judul\".")
        return
    lines, current = [], None
    for f in files:
        if f.tier != current:
            current = f.tier
            lines.append(f"\n{f.tier.upper()} (otomatis: {'ya' if auto[f.tier] else 'tidak'})")
        lines.append(f"#{f.id} [{f.kind}] {f.title}")
    await message.answer("\n".join(lines).strip())


@router.message(Command("hapusfile"))
async def delete_package_file(message: Message, ctx: AppContext, command: CommandObject) -> None:
    args = _args(command)
    if len(args) != 1 or not args[0].isdigit():
        raise ValidationFailed("Format: /hapusfile ID")
    async with ctx.db.begin() as s:
        await pk.delete_file(s, int(args[0]), f"tg:{message.from_user.id}")
    await message.answer("File paket dihapus.")


@router.message(Command("kirimpaket"))
async def send_package(message: Message, ctx: AppContext, command: CommandObject) -> None:
    args = _args(command)
    if len(args) != 2:
        raise ValidationFailed("Format: /kirimpaket ID_TELEGRAM|KODE_PESANAN paket")
    target, tier = args
    if target.isdigit():
        tg_id = int(target)
    else:
        async with ctx.db.session() as s:
            tg_id = (await osvc.get_order(s, target)).user.tg_id
    n = await pk.send_package(ctx, tg_id, tier, actor=f"tg:{message.from_user.id}")
    await message.answer(f"Paket {tier.lower()} terkirim ke {tg_id}: {n} file.")


@router.message(Command("autopaket"))
async def auto_package(message: Message, ctx: AppContext, command: CommandObject) -> None:
    args = _args(command)
    if args:
        if len(args) != 2 or args[1].lower() not in ("on", "off"):
            raise ValidationFailed("Format: /autopaket paket on|off")
        async with ctx.db.begin() as s:
            await pk.set_auto(s, args[0], args[1].lower() == "on", f"tg:{message.from_user.id}")
    async with ctx.db.session() as s:
        auto = await pk.auto_settings(s)
    await message.answer("Pengiriman otomatis saat lunas:\n" + "\n".join(f"- {t}: {'ON' if on else 'off'}" for t, on in auto.items()))
