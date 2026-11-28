from __future__ import annotations

from datetime import datetime
from typing import Any

from app.models import Order, Product, ServiceRequest, Ticket
from app.services.service_requests import CATEGORIES


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def order_dict(order: Order, *, admin: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": order.public_id,
        "status": order.status,
        "currency": order.currency,
        "total": order.total,
        "created_at": iso(order.created_at),
        "expires_at": iso(order.expires_at),
        "paid_at": iso(order.paid_at),
        "fulfilled_at": iso(order.fulfilled_at),
        "lines": [
            {"sku": ln.sku, "name": ln.name, "kind": ln.kind, "qty": ln.qty, "unit_price": ln.unit_price, "line_total": ln.line_total}
            for ln in order.lines
        ],
    }
    if admin:
        data.update(
            buyer={"tg_id": order.user.tg_id, "username": order.user.username, "name": order.user.first_name},
            provider=order.provider,
            provider_ref=order.provider_ref,
            needs_refund=order.needs_refund,
            review_reason=order.review_reason,
        )
    return data


def product_dict(p: Product, *, stock: int | None = None, admin: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "sku": p.sku,
        "name": p.name,
        "description": p.description,
        "price_idr": p.price_idr,
        "price_stars": p.price_stars,
        "kind": p.kind,
        "max_per_order": p.max_per_order,
        "stock": stock,
        "cover_url": f"/covers/{p.sku}.svg",
    }
    if admin:
        data.update(is_active=p.is_active, sort_order=p.sort_order, has_payload=bool(p.payload), payload=p.payload)
    return data


def service_dict(r: ServiceRequest, *, admin: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": r.public_id,
        "category": r.category,
        "category_label": CATEGORIES.get(r.category, r.category),
        "title": r.title,
        "details": r.details,
        "budget_idr": r.budget_idr,
        "status": r.status,
        "created_at": iso(r.created_at),
        "updated_at": iso(r.updated_at),
    }
    if admin:
        data.update(contact=r.contact, admin_note=r.admin_note, buyer={"tg_id": r.user.tg_id, "username": r.user.username})
    return data


def ticket_dict(t: Ticket) -> dict[str, Any]:
    return {
        "id": t.id,
        "question": t.question,
        "status": t.status,
        "answer": t.answer,
        "created_at": iso(t.created_at),
        "buyer": {"tg_id": t.user.tg_id, "username": t.user.username},
    }
