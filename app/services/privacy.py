from __future__ import annotations

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ConflictError, Forbidden, NotFoundError
from app.models import AuditLog, LoyaltyEvent, Order, ServiceRequest, Ticket, User
from app.services.audit import audit
from app.states import OrderStatus, ServiceStatus

REDACTED = "[dihapus]"
BLOCKING_ORDER_STATUSES = (OrderStatus.PENDING, OrderStatus.PAID, OrderStatus.NEEDS_REVIEW)


async def anonymize_user(s: AsyncSession, tg_id: int, actor: str, *, by_user: bool = False) -> User:
    """Hapus data pribadi pengguna (UU PDP). Pesanan dan pembayaran tetap disimpan untuk pembukuan tanpa identitas."""
    user = await s.scalar(select(User).where(User.tg_id == tg_id).with_for_update(of=User))
    if user is None or user.tg_id < 0:
        raise NotFoundError("Pengguna tidak ditemukan")
    if by_user and user.is_banned:
        raise Forbidden("Akun yang diblokir tidak bisa dihapus mandiri; hubungi admin")
    open_orders = await s.scalar(
        select(Order.id).where(Order.user_id == user.id, Order.status.in_([st.value for st in BLOCKING_ORDER_STATUSES])).limit(1)
    )
    if open_orders:
        raise ConflictError(
            "Masih ada pesanan yang belum selesai. Selesaikan atau batalkan dulu sebelum menghapus data.",
            code="open_orders",
        )
    open_services = await s.scalar(
        select(ServiceRequest.id)
        .where(
            ServiceRequest.user_id == user.id,
            ServiceRequest.status.in_([ServiceStatus.ACCEPTED.value, ServiceStatus.IN_PROGRESS.value]),
        )
        .limit(1)
    )
    if open_services:
        raise ConflictError("Masih ada pekerjaan jasa yang berjalan.", code="open_service_requests")
    old_tg = user.tg_id
    await s.execute(
        update(ServiceRequest)
        .where(ServiceRequest.user_id == user.id)
        .values(contact=REDACTED, details=REDACTED, title=REDACTED, admin_note=None)
    )
    await s.execute(update(Ticket).where(Ticket.user_id == user.id).values(question=REDACTED, answer=None))
    await s.execute(delete(LoyaltyEvent).where(LoyaltyEvent.user_id == user.id))
    await s.execute(update(AuditLog).where(AuditLog.actor == f"user:{old_tg}").values(actor="user:anonymized"))
    user.username = None
    user.first_name = "Pengguna terhapus"
    user.tg_id = -user.id
    user.blocked_bot = True
    await audit(s, actor, "user.anonymize", "user", user.id)
    return user
