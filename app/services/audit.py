from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog


async def audit(
    s: AsyncSession, actor: str, action: str, entity: str, entity_id: str | int, data: dict[str, Any] | None = None
) -> None:
    s.add(AuditLog(actor=actor[:64], action=action[:64], entity=entity[:32], entity_id=str(entity_id)[:64], data=data))
