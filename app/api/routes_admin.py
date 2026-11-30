from __future__ import annotations

import json
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select

from app.api.deps import get_ctx, require_admin
from app.api.schemas import (
    BanIn,
    KnowledgeIn,
    ProductIn,
    RefundIn,
    ServiceStatusIn,
    SimulatePaymentIn,
    StockIn,
    TicketAnswerIn,
)
from app.api.serializers import order_dict, product_dict, service_dict, ticket_dict
from app.errors import ConflictError, InvalidTransition, NotFoundError, PaymentError, ValidationFailed
from app.models import AuditLog, Delivery, KnowledgeChunk, Order, Payment, Product, ServiceRequest, StockItem, Ticket, User
from app.security import sign_payload
from app.services import ai as ai_svc
from app.services import catalog, orders as osvc
from app.services import service_requests as sr
from app.services.audit import audit
from app.services.payment_flow import process_confirmed_payment
from app.services.admin_ops import approve_and_deliver, fulfill_order, mark_paid_manual, refund_order
from app.services.paid_claim import claimed_ids
from app.services.payments import mark_duplicate_charge_refunded
from app.services.privacy import anonymize_user
from app.services.users import set_banned
from app.states import DeliveryStatus, OrderStatus, PaymentStatus, StockStatus, ensure_transition
from app.workers import run_once

router = APIRouter(prefix="/api/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)])

Limit = Annotated[int, Query(ge=1, le=100)]


@router.get("/stats")
async def stats(request: Request):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        by_status = dict((await s.execute(select(Order.status, func.count(Order.id)).group_by(Order.status))).all())
        revenue = dict(
            (
                await s.execute(
                    select(Order.currency, func.coalesce(func.sum(Order.total), 0)).where(
                        Order.status.in_([OrderStatus.PAID, OrderStatus.FULFILLED])
                    ).group_by(Order.currency)
                )
            ).all()
        )
        needs_attention = await s.scalar(select(func.count(Order.id)).where(Order.needs_refund.is_(True)))
        stuck = await s.scalar(
            select(func.count(Delivery.id)).where(Delivery.status.in_([DeliveryStatus.FAILED, DeliveryStatus.BLOCKED]))
        )
        users = await s.scalar(select(func.count(User.id)))
        open_tickets = await s.scalar(select(func.count(Ticket.id)).where(Ticket.status == "open"))
        new_requests = await s.scalar(select(func.count(ServiceRequest.id)).where(ServiceRequest.status == "new"))
        low_stock = (
            await s.execute(
                select(Product.sku, func.count(StockItem.id))
                .join(StockItem, StockItem.product_id == Product.id)
                .where(StockItem.status == StockStatus.AVAILABLE)
                .group_by(Product.sku)
                .having(func.count(StockItem.id) <= 3)
            )
        ).all()
    return {
        "data": {
            "features": ctx.features.enabled(),
            "orders_by_status": by_status,
            "revenue": {k: int(v) for k, v in revenue.items()},
            "orders_needing_refund": needs_attention or 0,
            "deliveries_stuck": stuck or 0,
            "users": users or 0,
            "open_tickets": open_tickets or 0,
            "new_service_requests": new_requests or 0,
            "low_stock": [{"sku": sku, "available": n} for sku, n in low_stock],
        }
    }


@router.get("/orders")
async def list_orders(
    request: Request, status: str | None = None, needs_refund: bool | None = None, limit: Limit = 20, before_id: int | None = None,
    q: Annotated[str | None, Query(max_length=64)] = None, claimed: bool | None = None,
):
    ctx = get_ctx(request)
    stmt = select(Order).order_by(Order.id.desc()).limit(limit + 1)
    if q and q.strip():
        term = q.strip().lstrip("@")
        like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        conds = [Order.public_id.ilike(like, escape="\\"), User.username.ilike(like, escape="\\"), User.first_name.ilike(like, escape="\\")]
        if term.isdigit():
            conds.append(User.tg_id == int(term))
        stmt = stmt.join(User, User.id == Order.user_id).where(or_(*conds))
    if status:
        try:
            stmt = stmt.where(Order.status == OrderStatus(status).value)
        except ValueError:
            raise ValidationFailed("Status tidak dikenal", details={"field": "status"}) from None
    if needs_refund is not None:
        stmt = stmt.where(Order.needs_refund.is_(needs_refund))
    if claimed:
        stmt = stmt.where(
            Order.status == OrderStatus.PENDING.value,
            Order.public_id.in_(
                select(AuditLog.entity_id).where(AuditLog.action == "payment.claimed", AuditLog.entity == "order")
            ),
        )
    if before_id:
        stmt = stmt.where(Order.id < before_id)
    async with ctx.db.session() as s:
        rows = list((await s.scalars(stmt)).all())
        page = rows[:limit]
        claims = await claimed_ids(s, [o.public_id for o in page if o.status == OrderStatus.PENDING.value])
    return {
        "data": [{**order_dict(o, admin=True), "claimed": o.public_id in claims} for o in page],
        "meta": {"next_cursor": page[-1].id if len(rows) > limit and page else None},
    }


@router.get("/orders/{public_id}")
async def get_order(request: Request, public_id: str):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        order = await osvc.get_order(s, public_id)
        payments = (await s.scalars(select(Payment).where(Payment.order_id == order.id).order_by(Payment.id))).all()
        delivery = await s.scalar(select(Delivery).where(Delivery.order_id == order.id))
        claims = await claimed_ids(s, [order.public_id])
    data = order_dict(order, admin=True)
    data["claimed"] = order.public_id in claims
    data["payments"] = [
        {"id": p.id, "provider": p.provider, "event_id": p.event_id, "amount": p.amount, "currency": p.currency, "status": p.status}
        for p in payments
    ]
    data["delivery"] = (
        {"status": delivery.status, "attempts": delivery.attempts, "last_error": delivery.last_error} if delivery else None
    )
    return {"data": data}


@router.post("/orders/{public_id}/approve")
async def approve(request: Request, public_id: str):
    order = await approve_and_deliver(get_ctx(request), public_id)
    return {"data": order_dict(order, admin=True)}


@router.post("/orders/{public_id}/mark-paid")
async def mark_paid(request: Request, public_id: str):
    order = await mark_paid_manual(get_ctx(request), public_id)
    return {"data": order_dict(order, admin=True)}


@router.post("/orders/{public_id}/cancel")
async def admin_cancel(request: Request, public_id: str):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        order = await osvc.admin_cancel_order(s, public_id, "admin")
        data = order_dict(order, admin=True)
    return {"data": data}


@router.post("/orders/{public_id}/refund")
async def refund(request: Request, public_id: str, body: RefundIn | None = None):
    body = body or RefundIn()
    order = await refund_order(get_ctx(request), public_id, manual_done=body.manual_done)
    return {"data": order_dict(order, admin=True)}


@router.post("/orders/{public_id}/fulfill")
async def fulfill(request: Request, public_id: str):
    order = await fulfill_order(get_ctx(request), public_id)
    return {"data": order_dict(order, admin=True)}


@router.post("/payments/{payment_id}/duplicate-refunded")
async def duplicate_refunded(request: Request, payment_id: int):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        p = await mark_duplicate_charge_refunded(s, payment_id, "admin")
        return {"data": {"id": p.id, "status": p.status}}


@router.get("/products")
async def list_products(request: Request):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        items = await catalog.list_products(s, active_only=False)
        out = [product_dict(p, stock=await catalog.available_stock(s, p.id) if p.kind == "key" else None, admin=True) for p in items]
    return {"data": out}


@router.post("/products", status_code=201)
async def upsert_product(request: Request, body: ProductIn):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        p = await catalog.upsert_product(s, **body.model_dump())
        await audit(s, "admin", "product.upsert", "product", p.sku)
        return {"data": product_dict(p, admin=True)}


@router.delete("/products/{sku}")
async def delete_product(request: Request, sku: str):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        name = await catalog.delete_product(s, sku)
        await audit(s, "admin", "product.delete", "product", sku, {"name": name})
    return {"data": {"deleted": sku}}


@router.get("/products/{sku}/stock/items")
async def stock_items(request: Request, sku: str, status: str | None = None):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        items = await catalog.list_stock_items(s, sku, status=status)
    return {"data": items}


@router.delete("/products/{sku}/stock/{item_id}")
async def delete_stock_item(request: Request, sku: str, item_id: int):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        await catalog.delete_stock_item(s, sku, item_id)
        await audit(s, "admin", "stock.delete", "product", sku, {"item": item_id})
    return {"data": {"deleted": item_id}}


@router.post("/products/{sku}/stock", status_code=201)
async def add_stock(request: Request, sku: str, body: StockIn):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        r = await catalog.add_stock(s, sku, body.secrets)
        await audit(s, "admin", "stock.add", "product", sku, {"added": r.added})
        product = await catalog.get_product_by_sku(s, sku)
        available = await catalog.available_stock(s, product.id)
    return {"data": {"added": r.added, "duplicates": r.duplicates, "rejected": r.rejected, "available": available}}


@router.get("/service-requests")
async def list_service_requests(request: Request, status: str | None = None, limit: Limit = 20):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        rows = await sr.list_service_requests(s, status=status, limit=limit)
    return {"data": [service_dict(r, admin=True) for r in rows]}


@router.patch("/service-requests/{public_id}")
async def update_service_request(request: Request, public_id: str, body: ServiceStatusIn):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        req = await sr.update_status(s, public_id, body.status, "admin", body.note)
        data, tg_id = service_dict(req, admin=True), req.user.tg_id
    try:
        await ctx.notifier.send_message(tg_id, f"Permintaan {public_id} diperbarui: status {body.status}." + (f"\nCatatan: {body.note}" if body.note else ""))
    except Exception:
        pass
    return {"data": data}


@router.get("/tickets")
async def list_tickets(request: Request, status: str = "open", limit: Limit = 20):
    ctx = get_ctx(request)
    stmt = select(Ticket).order_by(Ticket.id.desc() if status == "all" else Ticket.id).limit(limit)
    if status != "all":
        stmt = stmt.where(Ticket.status == status)
    async with ctx.db.session() as s:
        rows = (await s.scalars(stmt)).all()
    return {"data": [ticket_dict(t) for t in rows]}


@router.post("/tickets/{ticket_id}/answer")
async def answer_ticket(request: Request, ticket_id: int, body: TicketAnswerIn):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        t = await ai_svc.answer_ticket(s, ticket_id, body.answer)
        data, tg_id, question = ticket_dict(t), t.user.tg_id, t.question
    notified = True
    try:
        await ctx.notifier.send_message(tg_id, f"Jawaban admin untuk pertanyaan Anda:\n\"{question[:200]}\"\n\n{body.answer}")
    except Exception:
        notified = False
    return {"data": data, "meta": {"notified": notified}}


@router.post("/knowledge", status_code=201)
async def ingest(request: Request, body: KnowledgeIn):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        doc = await ai_svc.ingest_document(s, body.title, body.content)
        await audit(s, "admin", "kb.ingest", "knowledge", doc.title)
        chunks = await s.scalar(select(func.count(KnowledgeChunk.id)).where(KnowledgeChunk.doc_id == doc.id))
        return {"data": {"title": doc.title, "chunks": chunks or 0}}


@router.post("/users/{tg_id}/ban")
async def ban_user(request: Request, tg_id: int, body: BanIn):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        user = await set_banned(s, tg_id, body.banned)
        await audit(s, "admin", "user.ban" if body.banned else "user.unban", "user", user.id)
        return {"data": {"tg_id": user.tg_id, "banned": user.is_banned}}


@router.post("/users/{tg_id}/anonymize")
async def anonymize(request: Request, tg_id: int):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        user = await anonymize_user(s, tg_id, "admin")
        return {"data": {"id": user.id, "anonymized": True}}


@router.get("/audit")
async def audit_log(
    request: Request, entity: str | None = None, entity_id: str | None = None, action: str | None = None,
    limit: Limit = 50, before_id: int | None = None,
):
    ctx = get_ctx(request)
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit + 1)
    if entity:
        stmt = stmt.where(AuditLog.entity == entity)
    if entity_id:
        stmt = stmt.where(AuditLog.entity_id == entity_id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if before_id:
        stmt = stmt.where(AuditLog.id < before_id)
    async with ctx.db.session() as s:
        rows = list((await s.scalars(stmt)).all())
    page = rows[:limit]
    return {
        "data": [
            {"id": r.id, "actor": r.actor, "action": r.action, "entity": r.entity, "entity_id": r.entity_id,
             "data": r.data, "at": r.created_at.isoformat()}
            for r in page
        ],
        "meta": {"next_cursor": page[-1].id if len(rows) > limit and page else None},
    }


@router.post("/ops/sweep")
async def sweep(request: Request):
    return {"data": await run_once(get_ctx(request))}


@router.post("/dev/simulate-payment")
async def simulate_payment(request: Request, body: SimulatePaymentIn):
    """Hanya untuk lingkungan dev: meniru webhook gateway yang valid lewat jalur yang sama dengan produksi."""
    ctx = get_ctx(request)
    if ctx.settings.is_prod or "mock" not in ctx.providers:
        raise NotFoundError("Endpoint dev tidak aktif")
    async with ctx.db.session() as s:
        order = await osvc.get_order(s, body.order_id)
    payload = {
        "event_id": body.event_id or f"sim-{order.public_id}",
        "order_id": order.public_id,
        "amount": body.amount if body.amount is not None else order.total,
        "currency": order.currency,
        "status": "paid",
    }
    raw = json.dumps(payload).encode()
    ts = int(time.time())
    headers = {"x-timestamp": str(ts), "x-signature": sign_payload(ctx.settings.payment_hmac_secret.get_secret_value(), ts, raw)}
    event = ctx.providers["mock"].verify_webhook(headers, raw)
    result = await process_confirmed_payment(
        ctx, provider="mock", event_id=event.event_id, order_public_id=event.order_public_id,
        amount=event.amount, currency=event.currency, raw=event.raw,
    )
    return {"data": {"outcome": result.outcome.value}}
