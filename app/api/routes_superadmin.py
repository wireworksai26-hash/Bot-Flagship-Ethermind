from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import Field, StrictInt, StrictStr
from sqlalchemy import select

from app.api.deps import get_ctx, require_super
from app.api.schemas import Strict
from app.api.serializers import iso
from app.errors import ValidationFailed
from app.models import PackageDelivery
from app.services import orders as osvc
from app.services import packages as pk

router = APIRouter(prefix="/api/v1/admin/super", tags=["superadmin"], dependencies=[Depends(require_super)])


class LinkFileIn(Strict):
    tier: StrictStr = Field(min_length=3, max_length=12)
    title: StrictStr = Field(min_length=2, max_length=120)
    url: StrictStr = Field(min_length=8, max_length=1000)


class AutoIn(Strict):
    tier: StrictStr = Field(min_length=3, max_length=12)
    on: bool


class SendIn(Strict):
    tier: StrictStr = Field(min_length=3, max_length=12)
    tg_id: StrictInt | None = None
    order_id: StrictStr | None = Field(default=None, max_length=32)


def _file(f) -> dict:
    return {
        "id": f.id, "tier": f.tier, "title": f.title, "kind": f.kind, "created_by": f.created_by,
        "created_at": iso(f.created_at), "url": f.ref if f.kind == "link" else None,
    }


@router.get("/packages")
async def overview(request: Request):
    ctx = get_ctx(request)
    async with ctx.db.session() as s:
        files = await pk.list_files(s)
        auto = await pk.auto_settings(s)
        sent = (await s.scalars(select(PackageDelivery).order_by(PackageDelivery.id.desc()).limit(20))).all()
    return {"data": {
        "tiers": list(pk.TIERS),
        "files": [_file(f) for f in files],
        "auto": auto,
        "recent": [
            {"id": d.id, "tg_id": d.tg_id, "tier": d.tier, "order": d.order_public_id, "by": d.sent_by,
             "files": d.files_count, "at": iso(d.created_at)}
            for d in sent
        ],
        "note": "File dokumen diunggah lewat bot (kirim file dengan keterangan paket). Dasbor mengelola tautan, pengiriman, dan otomatisasi.",
    }}


@router.post("/packages/files", status_code=201)
async def add_link(request: Request, body: LinkFileIn):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        row = await pk.add_file(s, tier=body.tier, title=body.title, kind="link", ref=body.url, actor="dashboard:super")
        data = _file(row)
    return {"data": data}


@router.delete("/packages/files/{file_id}")
async def remove(request: Request, file_id: int):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        await pk.delete_file(s, file_id, "dashboard:super")
    return {"data": {"deleted": file_id}}


@router.put("/packages/auto")
async def set_auto(request: Request, body: AutoIn):
    ctx = get_ctx(request)
    async with ctx.db.begin() as s:
        await pk.set_auto(s, body.tier, body.on, "dashboard:super")
    async with ctx.db.session() as s:
        return {"data": await pk.auto_settings(s)}


@router.post("/packages/send")
async def send(request: Request, body: SendIn):
    ctx = get_ctx(request)
    if (body.tg_id is None) == (body.order_id is None):
        raise ValidationFailed("Isi salah satu: tg_id atau order_id")
    tg_id = body.tg_id
    if tg_id is None:
        async with ctx.db.session() as s:
            tg_id = (await osvc.get_order(s, body.order_id)).user.tg_id
    n = await pk.send_package(ctx, tg_id, body.tier, actor="dashboard:super")
    return {"data": {"tg_id": tg_id, "tier": body.tier.lower(), "files": n}}
