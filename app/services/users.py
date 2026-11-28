from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.errors import NotFoundError
from app.models import User
from app.util import clean_text


async def upsert_user(
    s: AsyncSession, tg_id: int, username: str | None = None, first_name: str | None = None
) -> User:
    username = clean_text(username)[:64] if username else None
    first_name = clean_text(first_name)[:128] if first_name else None
    user = await s.scalar(select(User).where(User.tg_id == tg_id))
    if user is None:
        try:
            async with s.begin_nested():
                user = User(tg_id=tg_id, username=username, first_name=first_name)
                s.add(user)
                await s.flush()
            return user
        except IntegrityError:
            user = await s.scalar(select(User).where(User.tg_id == tg_id))
            if user is None:
                raise
    user.username = username or user.username
    user.first_name = first_name or user.first_name
    user.last_seen_at = utcnow()
    return user


async def get_user_by_tg(s: AsyncSession, tg_id: int) -> User:
    user = await s.scalar(select(User).where(User.tg_id == tg_id))
    if user is None:
        raise NotFoundError("Pengguna tidak ditemukan")
    return user


async def set_banned(s: AsyncSession, tg_id: int, banned: bool) -> User:
    user = await get_user_by_tg(s, tg_id)
    user.is_banned = banned
    return user
