from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.config import Settings
from app.errors import Forbidden
from app.models import LoyaltyEvent, User


@dataclass
class CheckinResult:
    awarded: int
    total: int
    already: bool
    day: str


def local_day(now: datetime, tz_name: str) -> str:
    return now.astimezone(ZoneInfo(tz_name)).date().isoformat()


async def total_points(s: AsyncSession, user: User) -> int:
    return int(await s.scalar(select(func.coalesce(func.sum(LoyaltyEvent.points), 0)).where(LoyaltyEvent.user_id == user.id)) or 0)


async def checkin(s: AsyncSession, settings: Settings, user: User, *, now: datetime | None = None) -> CheckinResult:
    now = now or utcnow()
    if user.is_banned:
        raise Forbidden("Akun Anda tidak dapat check-in")
    day = local_day(now, settings.timezone)
    try:
        async with s.begin_nested():
            s.add(LoyaltyEvent(user_id=user.id, kind="checkin", points=settings.checkin_points, day=day, created_at=now))
            await s.flush()
    except IntegrityError:
        return CheckinResult(0, await total_points(s, user), True, day)
    return CheckinResult(settings.checkin_points, await total_points(s, user), False, day)


async def leaderboard(s: AsyncSession, limit: int = 10) -> list[tuple[str, int]]:
    rows = await s.execute(
        select(User.first_name, User.username, func.sum(LoyaltyEvent.points).label("pts"))
        .join(LoyaltyEvent, LoyaltyEvent.user_id == User.id)
        .where(User.is_banned.is_(False))
        .group_by(User.id)
        .order_by(func.sum(LoyaltyEvent.points).desc(), User.id)
        .limit(max(1, min(limit, 50)))
    )
    return [((fn or un or "Anonim")[:20], int(pts)) for fn, un, pts in rows.all()]
