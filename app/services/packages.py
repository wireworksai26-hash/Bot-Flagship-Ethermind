"""File paket yang diserahkan developer (superadmin) ke klien menurut paket basic, pro, atau flagship.

Paket lebih tinggi ikut menerima file paket di bawahnya: mengirim `pro` berarti file `basic` + file `pro`.
`ref` berupa file_id Telegram (kind=file) atau URL https (kind=link).
"""
from __future__ import annotations

import logging
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.context import AppContext
from app.errors import ConflictError, DeliveryBlocked, DeliveryTransient, NotFoundError, ValidationFailed
from app.models import Order, PackageDelivery, PackageFile, PackageSetting
from app.services.audit import audit
from app.util import clean_text

log = logging.getLogger("packages")

TIERS = ("basic", "pro", "flagship")
RANK = {t: i for i, t in enumerate(TIERS)}
# SKU produk "paket DP" -> paket. Pelunasan dikonfirmasi admin; pengiriman otomatis hanya bila diaktifkan per paket.
PACKAGE_SKUS = {"PAKET-BASIC-DP": "basic", "PAKET-PRO-DP": "pro", "PAKET-FLAGSHIP-DP": "flagship"}
MAX_FILES_PER_TIER = 50


def check_tier(tier: object) -> str:
    if not isinstance(tier, str) or tier.lower() not in RANK:
        raise ValidationFailed("Paket harus basic, pro, atau flagship", details={"field": "tier"})
    return tier.lower()


def _check_url(url: str) -> str:
    url = (url or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc or len(url) > 1000 or any(c.isspace() for c in url):
        raise ValidationFailed("Tautan harus https:// yang valid", details={"field": "ref"})
    return url


async def add_file(s: AsyncSession, *, tier: str, title: str, kind: str, ref: str, actor: str) -> PackageFile:
    tier = check_tier(tier)
    title = clean_text(title or "")
    if not 2 <= len(title) <= 120:
        raise ValidationFailed("Judul 2-120 karakter", details={"field": "title"})
    if kind not in ("file", "link"):
        raise ValidationFailed("Jenis harus file atau link", details={"field": "kind"})
    ref = _check_url(ref) if kind == "link" else (ref or "").strip()
    if not ref or len(ref) > 1000:
        raise ValidationFailed("Referensi file kosong", details={"field": "ref"})
    count = len((await s.scalars(select(PackageFile.id).where(PackageFile.tier == tier))).all())
    if count >= MAX_FILES_PER_TIER:
        raise ValidationFailed(f"Maksimal {MAX_FILES_PER_TIER} file per paket")
    row = PackageFile(tier=tier, title=title, kind=kind, ref=ref, created_by=actor)
    s.add(row)
    await s.flush()
    await audit(s, actor, "package.file_added", "package_file", str(row.id), {"tier": tier, "title": title, "kind": kind})
    return row


async def list_files(s: AsyncSession, tier: str | None = None) -> list[PackageFile]:
    q = select(PackageFile).order_by(PackageFile.id)
    if tier is not None:
        q = q.where(PackageFile.tier == check_tier(tier))
    rows = list((await s.scalars(q)).all())
    return sorted(rows, key=lambda f: (RANK.get(f.tier, 99), f.id))


async def delete_file(s: AsyncSession, file_id: int, actor: str) -> None:
    row = await s.get(PackageFile, file_id)
    if row is None:
        raise NotFoundError("File paket tidak ditemukan")
    await audit(s, actor, "package.file_deleted", "package_file", str(row.id), {"tier": row.tier, "title": row.title})
    await s.delete(row)


async def files_for(s: AsyncSession, tier: str) -> list[PackageFile]:
    tier = check_tier(tier)
    return [f for f in await list_files(s) if RANK[f.tier] <= RANK[tier]]


async def auto_settings(s: AsyncSession) -> dict[str, bool]:
    rows = {r.tier: bool(r.auto_send) for r in (await s.scalars(select(PackageSetting))).all()}
    return {t: rows.get(t, False) for t in TIERS}


async def set_auto(s: AsyncSession, tier: str, on: bool, actor: str) -> None:
    tier = check_tier(tier)
    row = await s.get(PackageSetting, tier)
    if row is None:
        s.add(PackageSetting(tier=tier, auto_send=bool(on)))
    else:
        row.auto_send = bool(on)
    await audit(s, actor, "package.auto_send", "package", tier, {"on": bool(on)})


async def send_package(
    ctx: AppContext, tg_id: int, tier: str, *, actor: str, order_public_id: str | None = None
) -> int:
    """Kirim semua file paket (dan paket di bawahnya) ke klien. Mengembalikan jumlah file terkirim."""
    tier = check_tier(tier)
    if not isinstance(tg_id, int) or isinstance(tg_id, bool) or tg_id <= 0:
        raise ValidationFailed("ID Telegram klien harus angka positif", details={"field": "tg_id"})
    async with ctx.db.session() as s:
        files = await files_for(s, tier)
        if order_public_id is not None and await s.scalar(
            select(PackageDelivery.id).where(PackageDelivery.order_public_id == order_public_id)
        ):
            raise ConflictError("Paket untuk pesanan ini sudah pernah dikirim")
    if not files:
        raise ValidationFailed(f"Belum ada file untuk paket {tier}. Upload dulu.", code="no_files")
    try:
        await ctx.notifier.send_message(
            tg_id,
            f"🎁 Paket {tier.capitalize()} Anda siap. Berikut {len(files)} file dari {ctx.settings.store_name}. "
            "Simpan baik-baik; hubungi admin bila ada yang tidak bisa dibuka.",
        )
        for f in files:
            if f.kind == "file":
                await ctx.notifier.send_document(tg_id, f.ref, f.title)
            else:
                await ctx.notifier.send_message(tg_id, f"{f.title}:\n{f.ref}")
    except DeliveryBlocked:
        raise ConflictError("Klien belum menekan Start di bot atau sudah memblokirnya", code="client_blocked") from None
    except DeliveryTransient as exc:
        raise ConflictError(f"Telegram sedang bermasalah ({exc}); coba lagi", code="telegram_transient") from None
    try:
        async with ctx.db.begin() as s:
            s.add(PackageDelivery(tg_id=tg_id, tier=tier, order_public_id=order_public_id, sent_by=actor, files_count=len(files)))
            await audit(s, actor, "package.sent", "package", tier, {"tg_id": tg_id, "files": len(files), "order": order_public_id})
    except IntegrityError:
        log.warning("Catatan pengiriman paket ganda untuk pesanan %s", order_public_id)
    return len(files)


async def auto_send_for_order(ctx: AppContext, public_id: str) -> int:
    """Dipanggil setelah pesanan lunas. Mengirim paket bila pesanan memuat produk paket dan pengiriman otomatis aktif.

    Tidak pernah melempar: kegagalan hanya dicatat dan admin diberi tahu, supaya alur pembayaran tidak terganggu.
    """
    try:
        async with ctx.db.session() as s:
            order = await s.scalar(select(Order).where(Order.public_id == public_id))
            if order is None or order.status not in ("paid", "fulfilled"):
                return 0
            tiers = {PACKAGE_SKUS[ln.sku] for ln in order.lines if ln.sku in PACKAGE_SKUS}
            if not tiers:
                return 0
            top = max(tiers, key=RANK.__getitem__)
            if not (await auto_settings(s))[top]:
                return 0
            tg_id = order.user.tg_id
        n = await send_package(ctx, tg_id, top, actor="system:auto", order_public_id=public_id)
        await ctx.notifier.alert_admins(f"Paket {top} otomatis terkirim ke {tg_id} untuk pesanan {public_id} ({n} file).")
        return n
    except ConflictError as exc:
        if exc.code != "conflict":
            await _alert(ctx, f"Paket otomatis untuk pesanan {public_id} gagal: {exc.message}")
        return 0
    except Exception:
        log.exception("Pengiriman paket otomatis gagal untuk %s", public_id)
        await _alert(ctx, f"Paket otomatis untuk pesanan {public_id} gagal. Kirim manual dengan /kirimpaket.")
        return 0


async def _alert(ctx: AppContext, text: str) -> None:
    try:
        await ctx.notifier.alert_admins(text)
    except Exception:
        log.warning("Alert gagal dikirim", exc_info=True)
