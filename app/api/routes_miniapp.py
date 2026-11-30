from __future__ import annotations

import io
import logging

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import func, select

from app.api.deps import get_ctx, load_user, miniapp_identity, require_feature
from app.api.schemas import OrderIn, ServiceRequestIn
from app.api.serializers import order_dict, product_dict, service_dict
from app.errors import NotFoundError, ValidationFailed
from app.models import ChargeRecord, Order, Product
from app.payments.registry import default_provider_for
from app.security import WebAppUser
from app.services import catalog, loyalty
from app.services import orders as osvc
from app.services import service_requests as sr
from app.services.charges import get_or_create_charge
from app.services.checkout import start_checkout
from app.services.paid_claim import claim_paid, claimed_ids
from app.states import OrderStatus, ProductKind

log = logging.getLogger("miniapp")
router = APIRouter(prefix="/api/v1/miniapp", tags=["miniapp"], dependencies=[Depends(require_feature("miniapp"))])


def _charge_dict(charge) -> dict:
    return {
        "provider": charge.provider,
        "reference": charge.reference,
        "amount": charge.amount,
        "currency": charge.currency,
        "instructions": charge.instructions,
        "has_qr": bool(charge.qr_payload),
        "expires_at": charge.expires_at.isoformat() if charge.expires_at else None,
    }


@router.get("/me")
async def me(request: Request, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        user = await load_user(ctx, s, identity)
        points = await loyalty.total_points(s, user) if ctx.features.loyalty else None
    return {
        "data": {
            "tg_id": user.tg_id,
            "name": user.first_name,
            "username": user.username,
            "store_name": ctx.settings.store_name,
            "tagline": ctx.settings.store_tagline,
            "support_username": ctx.settings.support_username.strip().lstrip("@") or None,
            "points": points,
            "features": ctx.features.enabled(),
            "currencies": sorted({c for p in ctx.providers.values() for c in p.currencies}),
            "service_categories": sr.CATEGORIES if ctx.features.service_orders else None,
        }
    }


@router.get("/profile")
async def profile(request: Request, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        user = await load_user(ctx, s, identity)
        rows = (await s.execute(
            select(Order.status, Order.currency, func.count(Order.id), func.coalesce(func.sum(Order.total), 0))
            .where(Order.user_id == user.id).group_by(Order.status, Order.currency)
        )).all()
        points = await loyalty.total_points(s, user) if ctx.features.loyalty else None
        member_since = user.created_at
    total = sum(r[2] for r in rows)
    done = [r for r in rows if r[0] in (OrderStatus.PAID.value, OrderStatus.FULFILLED.value)]
    open_orders = sum(r[2] for r in rows if r[0] == OrderStatus.PENDING.value)
    return {"data": {
        "tg_id": user.tg_id,
        "username": user.username,
        "name": user.first_name,
        "member_since": member_since.isoformat() if member_since else None,
        "orders_total": total,
        "orders_paid": sum(r[2] for r in done),
        "orders_open": open_orders,
        "spent_idr": sum(r[3] for r in done if r[1] == "IDR"),
        "spent_stars": sum(r[3] for r in done if r[1] == "XTR"),
        "points": points,
    }}


@router.get("/products")
async def products(request: Request, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        await load_user(ctx, s, identity)
        items = await catalog.list_products(s)
        out = [
            product_dict(p, stock=await catalog.available_stock(s, p.id) if p.kind == ProductKind.KEY else None)
            for p in items
        ]
    return {"data": out}


@router.post("/orders", status_code=201)
async def create(request: Request, body: OrderIn, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    result = await start_checkout(ctx, identity, [(i.sku, i.qty) for i in body.items], body.currency)
    data = order_dict(result.order)
    data["payment"] = _charge_dict(result.charge)
    return Response(
        content=__import__("json").dumps({"data": data}),
        status_code=201,
        media_type="application/json",
        headers={"Location": f"/api/v1/miniapp/orders/{result.order.public_id}"},
    )


@router.get("/orders")
async def my_orders(request: Request, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        user = await load_user(ctx, s, identity)
        rows = await osvc.list_user_orders(s, user, 20)
    return {"data": [order_dict(o) for o in rows]}


@router.get("/orders/{public_id}")
async def my_order(request: Request, public_id: str, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        user = await load_user(ctx, s, identity)
        order = await osvc.get_order(s, public_id, user=user)
    data = order_dict(order)
    if order.status == OrderStatus.PENDING:
        data["payment"] = _charge_dict(await get_or_create_charge(ctx, order))
        async with ctx.db.session() as s:
            data["claimed"] = order.public_id in await claimed_ids(s, [order.public_id])
    return {"data": data}


@router.post("/orders/{public_id}/cancel")
async def cancel(request: Request, public_id: str, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        user = await load_user(ctx, s, identity)
        order = await osvc.cancel_order(s, public_id, user)
    return {"data": order_dict(order)}


@router.post("/orders/{public_id}/claim-paid")
async def claim_paid_route(request: Request, public_id: str, identity: WebAppUser = Depends(miniapp_identity)):
    """Pembeli QRIS statis mengaku sudah bayar. Hanya memberi tahu admin; status pesanan tidak berubah."""
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        user = await load_user(ctx, s, identity)
        order = await osvc.get_order(s, public_id, user=user)
        charge = await s.scalar(select(ChargeRecord).where(ChargeRecord.order_id == order.id))
    if order.status != OrderStatus.PENDING:
        raise ValidationFailed("Pesanan ini tidak lagi menunggu pembayaran")
    if charge is None or charge.provider != "qris_static":
        raise ValidationFailed("Pesanan ini tidak dibayar lewat QRIS manual")
    result = await claim_paid(ctx, order, tg_id=identity.tg_id, username=identity.username, first_name=identity.first_name)
    if result == "failed":
        raise ValidationFailed("Gagal menghubungi admin, coba lagi sebentar lagi")
    return {"data": {"result": result}}


@router.get("/orders/{public_id}/qr.png")
async def order_qr(request: Request, public_id: str, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        user = await load_user(ctx, s, identity)
        order = await osvc.get_order(s, public_id, user=user)
    if order.status != OrderStatus.PENDING:
        raise NotFoundError("QR hanya tersedia untuk pesanan yang menunggu pembayaran")
    charge = await get_or_create_charge(ctx, order)
    if not charge.qr_payload:
        raise NotFoundError("Pesanan ini tidak memakai QR")
    return Response(content=render_qr_png(charge.qr_payload), media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/orders/{public_id}/invoice-link")
async def invoice_link(request: Request, public_id: str, identity: WebAppUser = Depends(miniapp_identity)):
    """Tautan invoice Telegram Stars untuk dibuka dengan WebApp.openInvoice."""
    from aiogram.types import LabeledPrice

    from app.clock import utcnow

    ctx = get_ctx(request)
    if ctx.bot is None:
        raise NotFoundError("Pembayaran Stars membutuhkan bot aktif")
    async with ctx.db.begin() as s:
        user = await load_user(ctx, s, identity)
        order = await osvc.get_order(s, public_id, user=user)
    if order.currency != "XTR" or order.status != OrderStatus.PENDING or order.expires_at <= utcnow():
        raise NotFoundError("Pesanan ini tidak bisa dibayar dengan Stars")
    url = await ctx.bot.create_invoice_link(
        title=f"Pesanan {order.public_id}"[:32],
        description=(" + ".join(f"{ln.name} x{ln.qty}" for ln in order.lines) or "Pesanan")[:255],
        payload=order.public_id,
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label="Total", amount=order.total)],
    )
    return {"data": {"url": url}}


def render_qr_png(payload: str) -> bytes:
    import qrcode

    img = qrcode.make(payload, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@router.post("/checkin")
async def checkin(request: Request, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    if not ctx.features.loyalty:
        raise NotFoundError("Fitur poin tidak aktif")
    async with ctx.db.begin() as s:
        user = await load_user(ctx, s, identity)
        res = await loyalty.checkin(s, ctx.settings, user)
    return {"data": {"awarded": res.awarded, "total": res.total, "already": res.already, "day": res.day}}


@router.get("/leaderboard")
async def leaderboard(request: Request, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    if not ctx.features.loyalty:
        raise NotFoundError("Fitur poin tidak aktif")
    async with ctx.db.begin() as s:
        await load_user(ctx, s, identity)
        board = await loyalty.leaderboard(s, 10)
    return {"data": [{"name": n, "points": p} for n, p in board]}


@router.get("/service-requests")
async def my_requests(request: Request, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    if not ctx.features.service_orders:
        raise NotFoundError("Fitur jasa tidak aktif")
    async with ctx.db.begin() as s:
        user = await load_user(ctx, s, identity)
        rows = await sr.list_service_requests(s, user=user)
    return {"data": [service_dict(r) for r in rows]}


@router.post("/service-requests", status_code=201)
async def create_request(request: Request, body: ServiceRequestIn, identity: WebAppUser = Depends(miniapp_identity)):
    ctx = get_ctx(request)
    if not ctx.features.service_orders:
        raise NotFoundError("Fitur jasa tidak aktif")
    async with ctx.db.begin() as s:
        user = await load_user(ctx, s, identity)
        req = await sr.create_service_request(
            s, ctx.settings, user,
            category=body.category, title=body.title, details=body.details,
            budget_idr=body.budget_idr, contact=body.contact,
        )
        data = service_dict(req)
    try:
        await ctx.notifier.alert_admins(f"Permintaan jasa baru {data['id']}: {data['title']}")
    except Exception:  # notifikasi gagal tidak boleh membatalkan permintaan yang sudah tersimpan
        log.warning("alert admin gagal untuk %s", data["id"], exc_info=True)
    return {"data": data}


__all__ = ["router", "render_qr_png", "ValidationFailed", "select", "Product"]
