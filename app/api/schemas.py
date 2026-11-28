from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ItemIn(Strict):
    sku: StrictStr = Field(min_length=2, max_length=40)
    qty: StrictInt = Field(ge=1, le=100)


class OrderIn(Strict):
    items: list[ItemIn] = Field(min_length=1, max_length=50)
    currency: Literal["IDR", "XTR"] = "IDR"


class ServiceRequestIn(Strict):
    category: StrictStr = Field(min_length=2, max_length=30)
    title: StrictStr = Field(min_length=3, max_length=120)
    details: StrictStr = Field(min_length=10, max_length=2000)
    budget_idr: StrictInt | None = Field(default=None, ge=1, le=1_000_000_000)
    contact: StrictStr = Field(min_length=3, max_length=120)


class ProductIn(Strict):
    sku: StrictStr
    name: StrictStr
    description: StrictStr = ""
    price_idr: StrictInt | None = None
    price_stars: StrictInt | None = None
    kind: Literal["file", "key", "link", "manual"] = "link"
    payload: StrictStr | None = None
    max_per_order: StrictInt = 5
    is_active: StrictBool = True
    sort_order: StrictInt = 0


class StockIn(Strict):
    secrets: list[StrictStr] = Field(min_length=1, max_length=1000)


class RefundIn(Strict):
    manual_done: StrictBool = False


class ServiceStatusIn(Strict):
    status: StrictStr
    note: StrictStr | None = Field(default=None, max_length=1000)


class TicketAnswerIn(Strict):
    answer: StrictStr = Field(min_length=2, max_length=2000)


class KnowledgeIn(Strict):
    title: StrictStr = Field(min_length=3, max_length=160)
    content: StrictStr = Field(min_length=20, max_length=50_000)


class SimulatePaymentIn(Strict):
    order_id: StrictStr = Field(max_length=32)
    amount: StrictInt | None = None
    event_id: StrictStr | None = Field(default=None, max_length=128)


class BanIn(Strict):
    banned: StrictBool
