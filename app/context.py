from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.config import Features, Settings
from app.db import Database
from app.payments.base import PaymentProvider
from app.security import RateLimiter, RedisRateLimiter
from app.services.ai import LLM
from app.services.delivery import Notifier


@dataclass
class AppContext:
    settings: Settings
    db: Database
    providers: dict[str, PaymentProvider]
    notifier: Notifier
    limiter: RateLimiter | RedisRateLimiter
    auth_fail_limiter: RateLimiter | RedisRateLimiter
    llm: LLM | None = None
    bot: Any = None
    dispatcher: Any = None
    extras: dict[str, Any] = field(default_factory=dict)

    @property
    def features(self) -> Features:
        return self.settings.features
