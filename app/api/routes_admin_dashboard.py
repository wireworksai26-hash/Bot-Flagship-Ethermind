from __future__ import annotations

import os
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, case, delete, func, or_, select

from app.api.deps import get_ctx, require_admin
from app.api.serializers import iso, service_dict
from app.clock import utcnow
from app.errors import NotFoundError
from app.models import (
    AuditLog,
    Delivery,
    KnowledgeChunk,
    KnowledgeDoc,
    LoyaltyEvent,
    Order,
    OrderLine,
    Payment,
    Product,
    ServiceRequest,
    StockItem,
    Ticket,
    User,
)
from app.services import catalog
from app.api.schemas import KnowledgeIn
from app.services.ai import preview_answer, update_document
from app.services.paid_claim import claimed_ids
from app.services.audit import audit
from app.services.persona import PRESETS, Persona, compile_system_prompt, default_persona, load_persona, persona_updated_at, save_persona
from app.services.service_requests import get_service_request
from app.states import DeliveryStatus, OrderStatus, PaymentStatus, StockStatus

router = APIRouter(prefix="/api/v1/admin", tags=["admin-dashboard"], dependencies=[Depends(require_admin)])

PAID = (OrderStatus.PAID.value, OrderStatus.FULFILLED.value)


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _local_midnight(day, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tz).astimezone(timezone.utc)


@router.get("/overview")
async def overview(request: Request, days: Annotated[int, Query(ge=7, le=90)] = 14):
    ctx = get_ctx(request)
    tz = ZoneInfo(ctx.settings.timezone)
    now = utcnow()
    today = now.astimezone(tz).date()
    window = max(days, 30)
    start_day = today - timedelta(days=window - 1)
    start_utc = _local_midnight(start_day, tz)

    async with ctx.db.session() as s:
        paid_rows = (
            await s.execute(
                select(Order.paid_at, Order.total, Order.currency).where(Order.status.in_(PAID), Order.paid_at >= start_utc)
            )
        ).all()
        created_rows = (await s.scalars(select(Order.created_at).where(Order.created_at >= start_utc))).all()

        by_day: dict = defaultdict(lambda: {"revenue_idr": 0, "revenue_xtr": 0, "orders": 0, "paid_orders": 0})
        periods = {"today": defaultdict(int), "d7": defaultdict(int), "d30": defaultdict(int)}
        for paid_at, total, currency in paid_rows:
            day = paid_at.astimezone(tz).date()
            key = "revenue_idr" if currency == "IDR" else "revenue_xtr"
            by_day[day][key] += int(total)
            by_day[day]["paid_orders"] += 1
            age = (today - day).days
            if age == 0:
                periods["today"][currency] += int(total)
            if age < 7:
                periods["d7"][currency] += int(total)
            if age < 30:
                periods["d30"][currency] += int(total)
        created_30 = 0
        for created in created_rows:
            day = created.astimezone(tz).date()
            by_day[day]["orders"] += 1
            if (today - day).days < 30:
                created_30 += 1
        paid_30 = sum(1 for paid_at, _, _ in paid_rows if (today - paid_at.astimezone(tz).date()).days < 30)

        series = [
            {"date": (today - timedelta(days=i)).isoformat(), **by_day[today - timedelta(days=i)]}
            for i in range(days - 1, -1, -1)
        ]

        counts = {
            "needs_review": await s.scalar(select(func.count(Order.id)).where(Order.status == OrderStatus.NEEDS_REVIEW)) or 0,
            "needs_refund": await s.scalar(select(func.count(Order.id)).where(Order.needs_refund.is_(True))) or 0,
            "deliveries_stuck": await s.scalar(
                select(func.count(Delivery.id)).where(Delivery.status.in_([DeliveryStatus.FAILED, DeliveryStatus.BLOCKED]))
            ) or 0,
            "open_tickets": await s.scalar(select(func.count(Ticket.id)).where(Ticket.status == "open")) or 0,
            "new_service_requests": await s.scalar(select(func.count(ServiceRequest.id)).where(ServiceRequest.status == "new")) or 0,
            "claimed_pending": await s.scalar(
                select(func.count(Order.id)).where(
                    Order.status == OrderStatus.PENDING,
                    Order.public_id.in_(select(AuditLog.entity_id).where(AuditLog.action == "payment.claimed", AuditLog.entity == "order")),
                )
            ) or 0,
            "pending_orders": await s.scalar(select(func.count(Order.id)).where(Order.status == OrderStatus.PENDING, Order.expires_at > now)) or 0,
            "users": await s.scalar(select(func.count(User.id)).where(User.tg_id > 0)) or 0,
        }

        items: list[dict] = []
        claimed_orders = (
            await s.scalars(
                select(Order).where(
                    Order.status == OrderStatus.PENDING,
                    Order.public_id.in_(select(AuditLog.entity_id).where(AuditLog.action == "payment.claimed", AuditLog.entity == "order")),
                ).order_by(Order.id.desc()).limit(8)
            )
        ).all()
        for o in claimed_orders:
            items.append({"kind": "order_claim", "page": "orders", "ref": o.public_id,
                          "title": f"Pesanan {o.public_id} menunggu konfirmasi bayar",
                          "detail": f"Pembeli mengaku sudah bayar Rp{o.total:,}".replace(",", ".") if o.currency == "IDR" else "Pembeli mengaku sudah bayar",
                          "at": iso(o.created_at)})
        review = (
            await s.scalars(select(Order).where(Order.status == OrderStatus.NEEDS_REVIEW).order_by(Order.id.desc()).limit(5))
        ).all()
        for o in review:
            items.append({"kind": "order_review", "page": "orders", "ref": o.public_id, "title": f"Pesanan {o.public_id} perlu ditinjau",
                          "detail": o.review_reason or "Ditahan untuk tinjauan admin", "at": iso(o.created_at)})
        refund = (
            await s.scalars(
                select(Order).where(Order.needs_refund.is_(True), Order.status != OrderStatus.NEEDS_REVIEW,
                                    Order.status != OrderStatus.REFUNDED).order_by(Order.id.desc()).limit(5)
            )
        ).all()
        for o in refund:
            items.append({"kind": "order_refund", "page": "orders", "ref": o.public_id, "title": f"Pesanan {o.public_id} perlu refund",
                          "detail": "Pembayaran ganda atau selisih jumlah", "at": iso(o.created_at)})
        stuck = (
            await s.execute(
                select(Order.public_id, Delivery.status, Delivery.last_error, Order.created_at)
                .join(Delivery, Delivery.order_id == Order.id)
                .where(Delivery.status.in_([DeliveryStatus.FAILED, DeliveryStatus.BLOCKED]))
                .order_by(Delivery.id.desc()).limit(5)
            )
        ).all()
        for pid, status, err, created in stuck:
            items.append({"kind": "delivery", "page": "orders", "ref": pid, "title": f"Pengiriman {pid} tertahan",
                          "detail": "Pembeli memblokir bot" if status == DeliveryStatus.BLOCKED else (err or "Gagal terkirim"), "at": iso(created)})
        tickets = (await s.scalars(select(Ticket).where(Ticket.status == "open").order_by(Ticket.id.desc()).limit(4))).all()
        for t in tickets:
            items.append({"kind": "ticket", "page": "tickets", "ref": str(t.id), "title": f"Pertanyaan baru #{t.id}",
                          "detail": t.question[:120], "at": iso(t.created_at)})
        services = (
            await s.scalars(select(ServiceRequest).where(ServiceRequest.status == "new").order_by(ServiceRequest.id.desc()).limit(4))
        ).all()
        for r in services:
            items.append({"kind": "service", "page": "services", "ref": r.public_id, "title": f"Permintaan jasa {r.public_id}",
                          "detail": r.title, "at": iso(r.created_at)})
        items.sort(key=lambda x: x["at"] or "", reverse=True)

        top = (
            await s.execute(
                select(OrderLine.sku, OrderLine.name, Order.currency, func.sum(OrderLine.qty), func.sum(OrderLine.line_total))
                .join(Order, Order.id == OrderLine.order_id)
                .where(Order.status.in_(PAID), Order.paid_at >= _local_midnight(today - timedelta(days=29), tz))
                .group_by(OrderLine.sku, OrderLine.name, Order.currency)
                .order_by(func.sum(OrderLine.line_total).desc())
                .limit(5)
            )
        ).all()
        low = (
            await s.execute(
                select(Product.sku, Product.name, func.count(StockItem.id))
                .join(StockItem, StockItem.product_id == Product.id)
                .where(StockItem.status == StockStatus.AVAILABLE, Product.is_active.is_(True))
                .group_by(Product.sku, Product.name)
                .having(func.count(StockItem.id) <= 3)
                .order_by(func.count(StockItem.id))
            )
        ).all()

    return {
        "data": {
            "generated_at": iso(now),
            "build": (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "")[:7] or "lokal",
            "timezone": ctx.settings.timezone,
            "features": ctx.features.enabled(),
            "revenue": {k: {"idr": v.get("IDR", 0), "xtr": v.get("XTR", 0)} for k, v in periods.items()},
            "orders_30d": created_30,
            "paid_30d": paid_30,
            "conversion_30d": round(paid_30 / created_30, 4) if created_30 else None,
            "counts": counts,
            "attention_total": counts["claimed_pending"] + counts["needs_review"] + counts["needs_refund"] + counts["deliveries_stuck"] + counts["open_tickets"] + counts["new_service_requests"],
            "series": series,
            "attention": items[:14],
            "top_products": [{"sku": sku, "name": name, "currency": cur, "qty": int(q), "revenue": int(rev)} for sku, name, cur, q, rev in top],
            "low_stock": [{"sku": sku, "name": name, "available": int(n)} for sku, name, n in low],
        }
    }


@router.get("/users")
async def list_users(
    request: Request, q: str | None = Query(default=None, max_length=64), limit: Annotated[int, Query(ge=1, le=100)] = 25,
    before_id: int | None = None, banned: bool | None = None,
):
    ctx = get_ctx(request)
    stmt = select(User).where(User.tg_id > 0).order_by(User.id.desc()).limit(limit + 1)
    if q and q.strip():
        term = q.strip().lstrip("@")
        conds = [User.username.ilike(_like(term), escape="\\"), User.first_name.ilike(_like(term), escape="\\")]
        if term.isdigit():
            conds.append(User.tg_id == int(term))
        stmt = stmt.where(or_(*conds))
    if banned is not None:
        stmt = stmt.where(User.is_banned.is_(banned))
    if before_id:
        stmt = stmt.where(User.id < before_id)
    async with ctx.db.session() as s:
        rows = list((await s.scalars(stmt)).all())
        page = rows[:limit]
        ids = [u.id for u in page]
        stats: dict[int, tuple[int, int]] = {}
        points: dict[int, int] = {}
        if ids:
            for uid, n, spend in (
                await s.execute(
                    select(
                        Order.user_id,
                        func.count(Order.id),
                        func.coalesce(func.sum(case((and_(Order.status.in_(PAID), Order.currency == "IDR"), Order.total), else_=0)), 0),
                    ).where(Order.user_id.in_(ids)).group_by(Order.user_id)
                )
            ).all():
                stats[uid] = (int(n), int(spend))
            for uid, pts in (
                await s.execute(select(LoyaltyEvent.user_id, func.sum(LoyaltyEvent.points)).where(LoyaltyEvent.user_id.in_(ids)).group_by(LoyaltyEvent.user_id))
            ).all():
                points[uid] = int(pts)
    return {
        "data": [
            {
                "id": u.id, "tg_id": u.tg_id, "username": u.username, "name": u.first_name, "is_banned": u.is_banned,
                "blocked_bot": u.blocked_bot, "created_at": iso(u.created_at), "last_seen_at": iso(u.last_seen_at),
                "orders": stats.get(u.id, (0, 0))[0], "spend_idr": stats.get(u.id, (0, 0))[1], "points": points.get(u.id, 0),
            }
            for u in page
        ],
        "meta": {"next_cursor": page[-1].id if len(rows) > limit and page else None},
    }


@router.get("/products/{sku}/stock")
async def stock_detail(request: Request, sku: str):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        product = await catalog.get_product_by_sku(s, sku)
        rows = dict(
            (await s.execute(select(StockItem.status, func.count(StockItem.id)).where(StockItem.product_id == product.id).group_by(StockItem.status))).all()
        )
    return {"data": {"sku": sku, "kind": product.kind, "available": int(rows.get("available", 0)),
                     "reserved": int(rows.get("reserved", 0)), "sold": int(rows.get("sold", 0))}}


@router.get("/ai/status")
async def ai_status(request: Request):
    """Diagnosis cepat kenapa asisten AI tidak menjawab: sumber pengetahuan kosong, atau model belum dikonfigurasi."""
    ctx = get_ctx(request)
    st = ctx.settings
    async with ctx.db.session() as s:
        docs = await s.scalar(select(func.count(KnowledgeDoc.id))) or 0
        chunks = await s.scalar(select(func.count(KnowledgeChunk.id))) or 0
        products = await s.scalar(select(func.count(Product.id)).where(Product.is_active.is_(True))) or 0
    keys = {
        "anthropic": bool(st.anthropic_api_key.get_secret_value()),
        "nim": bool(st.nim_api_key.get_secret_value()),
        "gemini": bool(st.gemini_api_key.get_secret_value()),
        "groq": bool(st.groq_api_key.get_secret_value()),
    }
    return {"data": {
        "feature": bool(ctx.features.ai), "provider": st.ai_provider, "chain": st.ai_chain_names if st.ai_provider == "orchestrated" else None,
        "llm_ready": ctx.llm is not None, "keys": keys, "docs": int(docs), "chunks": int(chunks), "products": int(products),
        "min_score": st.ai_min_score,
    }}


@router.get("/knowledge")
async def list_knowledge(request: Request):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        docs = (
            await s.execute(
                select(KnowledgeDoc.id, KnowledgeDoc.title, KnowledgeDoc.created_at, func.count(KnowledgeChunk.id))
                .outerjoin(KnowledgeChunk, KnowledgeChunk.doc_id == KnowledgeDoc.id)
                .group_by(KnowledgeDoc.id, KnowledgeDoc.title, KnowledgeDoc.created_at)
                .order_by(KnowledgeDoc.id.desc())
            )
        ).all()
    return {"data": [{"id": i, "title": t, "created_at": iso(c), "chunks": int(n)} for i, t, c, n in docs]}


@router.get("/knowledge/{doc_id}")
async def get_knowledge(request: Request, doc_id: int):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        doc = await s.get(KnowledgeDoc, doc_id)
        if doc is None:
            raise NotFoundError("Dokumen tidak ditemukan")
    return {"data": {"id": doc.id, "title": doc.title, "content": doc.content}}


@router.put("/knowledge/{doc_id}")
async def update_knowledge(request: Request, doc_id: int, body: KnowledgeIn):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        doc = await update_document(s, doc_id, body.title, body.content)
        await audit(s, "admin", "kb.update", "knowledge", doc.title)
        return {"data": {"id": doc.id, "title": doc.title}}


@router.delete("/knowledge/{doc_id}")
async def delete_knowledge(request: Request, doc_id: int):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        doc = await s.get(KnowledgeDoc, doc_id)
        if doc is None:
            raise NotFoundError("Dokumen tidak ditemukan")
        title = doc.title
        await s.execute(delete(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc_id))
        await s.execute(delete(KnowledgeDoc).where(KnowledgeDoc.id == doc_id))
        await audit(s, "admin", "kb.delete", "knowledge", title)
    return {"data": {"deleted": True}}


@router.get("/service-requests/{public_id}")
async def service_detail(request: Request, public_id: str):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        req = await get_service_request(s, public_id)
    return {"data": service_dict(req, admin=True)}


@router.get("/payments/summary")
async def payments_summary(request: Request):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        rows = (await s.execute(select(Payment.status, func.count(Payment.id)).group_by(Payment.status))).all()
    return {"data": {status: int(n) for status, n in rows}, "duplicate_status": PaymentStatus.DUPLICATE_CHARGE.value}


# ---- Persona asisten AI ----
class PersonaPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=3, max_length=500)
    persona: Persona | None = None


def _persona_payload(persona: Persona, updated_at) -> dict:
    return {
        "persona": persona.model_dump(),
        "prompt": compile_system_prompt(persona),
        "updated_at": iso(updated_at) if updated_at else None,
        "presets": {k: {"label": v["label"], "description": v["description"], "persona": v["persona"].model_dump()} for k, v in PRESETS.items()},
        "llm_active": None,
    }


@router.get("/persona")
async def get_persona(request: Request):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        persona, updated = await load_persona(s), await persona_updated_at(s)
    data = _persona_payload(persona, updated)
    data["llm_active"] = ctx.llm is not None
    return {"data": data}


@router.put("/persona")
async def put_persona(request: Request, body: Persona):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        updated = await save_persona(s, body)
        await audit(s, "admin", "persona.update", "persona", "1", {"preset": body.preset, "name": body.name})
    data = _persona_payload(body, updated)
    data["llm_active"] = ctx.llm is not None
    return {"data": data}


@router.post("/persona/reset")
async def reset_persona(request: Request):
    ctx = get_ctx(request)
    persona = default_persona()
    async with ctx.db.begin() as s:
        updated = await save_persona(s, persona)
        await audit(s, "admin", "persona.reset", "persona", "1")
    data = _persona_payload(persona, updated)
    data["llm_active"] = ctx.llm is not None
    return {"data": data}


@router.post("/persona/preview")
async def preview_persona(request: Request, body: PersonaPreviewIn):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        persona = body.persona or await load_persona(s)
        result = await preview_answer(s, ctx.settings, persona, body.question, llm=ctx.llm)
    return {"data": {"answer": result.answer, "mode": result.mode, "reason": result.reason, "source": result.source,
                     "score": round(result.score, 2), "prompt": compile_system_prompt(persona)}}
