from __future__ import annotations

import re
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.config import Settings
from app.errors import ConflictError, Forbidden, InvalidTransition, NotFoundError, ValidationFailed
from app.models import ServiceRequest, User
from app.services.audit import audit
from app.states import SERVICE_TRANSITIONS, ServiceStatus
from app.util import clean_text, is_strict_int, new_public_id

CATEGORIES = {
    "setup_bot": "Setup bot toko",
    "mini_app": "Mini app",
    "chatbot_ai": "Chatbot AI",
    "perawatan": "Perawatan dan dukungan",
    "lainnya": "Lainnya",
}
OPEN_STATUSES = (ServiceStatus.NEW, ServiceStatus.QUOTED, ServiceStatus.ACCEPTED, ServiceStatus.IN_PROGRESS)
MAX_BUDGET = 1_000_000_000
_HAS_ALNUM = re.compile(r"[A-Za-z0-9]")


def validate_fields(category: str, title: str, details: str, budget_idr: int | None, contact: str) -> dict:
    if category not in CATEGORIES:
        raise ValidationFailed("Kategori tidak dikenal", details={"field": "category"})
    if not all(isinstance(v, str) for v in (title, details, contact)):
        raise ValidationFailed("Isian harus berupa teks")
    title = clean_text(title)
    details = clean_text(details, multiline=True)
    contact = clean_text(contact)
    if not 3 <= len(title) <= 120:
        raise ValidationFailed("Judul 3-120 karakter", details={"field": "title"})
    if not 10 <= len(details) <= 2000:
        raise ValidationFailed("Detail 10-2000 karakter", details={"field": "details"})
    if not 3 <= len(contact) <= 120 or not _HAS_ALNUM.search(contact):
        raise ValidationFailed("Kontak 3-120 karakter", details={"field": "contact"})
    if budget_idr is not None and (not is_strict_int(budget_idr) or not 0 < budget_idr <= MAX_BUDGET):
        raise ValidationFailed("Anggaran harus bilangan bulat positif", details={"field": "budget_idr"})
    return dict(category=category, title=title, details=details, contact=contact, budget_idr=budget_idr)


async def create_service_request(
    s: AsyncSession,
    settings: Settings,
    user: User,
    *,
    category: str,
    title: str,
    details: str,
    budget_idr: int | None,
    contact: str,
    now: datetime | None = None,
) -> ServiceRequest:
    now = now or utcnow()
    if user.is_banned:
        raise Forbidden("Akun Anda tidak dapat membuat permintaan")
    fields = validate_fields(category, title, details, budget_idr, contact)
    open_count = await s.scalar(
        select(func.count(ServiceRequest.id)).where(
            ServiceRequest.user_id == user.id, ServiceRequest.status.in_([st.value for st in OPEN_STATUSES])
        )
    )
    if (open_count or 0) >= settings.max_open_service_requests:
        raise ConflictError("Permintaan aktif Anda sudah terlalu banyak", code="too_many_open")
    dup = await s.scalar(
        select(ServiceRequest.id).where(
            ServiceRequest.user_id == user.id,
            ServiceRequest.title == fields["title"],
            ServiceRequest.details == fields["details"],
            ServiceRequest.created_at > now - timedelta(minutes=10),
        )
    )
    if dup:
        raise ConflictError("Permintaan yang sama baru saja dikirim", code="duplicate_request")
    req = ServiceRequest(public_id=new_public_id("JASA", 6), user_id=user.id, status=ServiceStatus.NEW, created_at=now, updated_at=now, **fields)
    req.user = user
    s.add(req)
    await s.flush()
    await audit(s, f"user:{user.tg_id}", "service.create", "service_request", req.public_id)
    return req


async def get_service_request(s: AsyncSession, public_id: str, *, user: User | None = None) -> ServiceRequest:
    req = await s.scalar(select(ServiceRequest).where(ServiceRequest.public_id == public_id))
    if req is None or (user is not None and req.user_id != user.id):
        raise NotFoundError("Permintaan tidak ditemukan")
    return req


async def list_service_requests(
    s: AsyncSession, *, user: User | None = None, status: str | None = None, limit: int = 20
) -> list[ServiceRequest]:
    stmt = select(ServiceRequest).order_by(ServiceRequest.id.desc()).limit(max(1, min(limit, 100)))
    if user is not None:
        stmt = stmt.where(ServiceRequest.user_id == user.id)
    if status:
        stmt = stmt.where(ServiceRequest.status == status)
    return list((await s.scalars(stmt)).all())


async def update_status(
    s: AsyncSession, public_id: str, new_status: str, actor: str, note: str | None = None
) -> ServiceRequest:
    try:
        target = ServiceStatus(new_status)
    except ValueError:
        raise ValidationFailed("Status tidak dikenal", details={"field": "status"}) from None
    req = await get_service_request(s, public_id)
    if target not in SERVICE_TRANSITIONS[ServiceStatus(req.status)]:
        raise InvalidTransition(f"Status {req.status} tidak bisa menjadi {target.value}")
    req.status = target
    if note:
        req.admin_note = clean_text(note, multiline=True)[:1000]
    req.updated_at = utcnow()
    await audit(s, actor, "service.status", "service_request", req.public_id, {"to": target.value})
    return req
