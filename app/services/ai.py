from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.config import Settings
from app.errors import ConflictError, Forbidden, NotFoundError, ValidationFailed
from app.models import KnowledgeChunk, KnowledgeDoc, Ticket, User
from app.services.ai_tools import facts_block, is_product_question, list_products


def kind_emoji(kind: str) -> str:
    return {"key": "🔑", "link": "🔗", "file": "📄", "manual": "🛠️"}.get(kind, "🛍️")
from app.services.persona import (  # noqa: F401  (SENTINEL dan UNKNOWN diekspor ulang untuk pemanggil lama)
    SENTINEL,
    UNKNOWN,
    Persona,
    compile_system_prompt,
    load_persona,
    reminder,
    should_escalate,
)
from app.util import clean_text

log = logging.getLogger("ai")

MAX_CHUNK = 450
MIN_CHUNK = 60
MAX_ANSWER = 1000
MAX_OPEN_TICKETS = 10

_TOKEN_RE = re.compile(r"[^\W_]{2,}", re.UNICODE)
_STOP = frozenset(
    "yang dan di ke dari untuk dengan atau ini itu pada adalah ada apa bagaimana berapa kapan saya kami kita anda "
    "bisa dapat akan sudah belum tidak the a an of to is are in on for and or how what when can do does".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOP]


def chunk_text(content: str) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
    chunks: list[str] = []
    buf = ""
    for para in paragraphs:
        if len(para) > MAX_CHUNK:
            if buf:
                chunks.append(buf)
                buf = ""
            sentence_buf = ""
            for sent in re.split(r"(?<=[.!?])\s+", para):
                while len(sent) > MAX_CHUNK:
                    if sentence_buf:
                        chunks.append(sentence_buf)
                        sentence_buf = ""
                    chunks.append(sent[:MAX_CHUNK])
                    sent = sent[MAX_CHUNK:]
                if len(sentence_buf) + len(sent) + 1 > MAX_CHUNK and sentence_buf:
                    chunks.append(sentence_buf)
                    sentence_buf = sent
                else:
                    sentence_buf = f"{sentence_buf} {sent}".strip()
            if sentence_buf:
                chunks.append(sentence_buf)
        elif len(para) < MIN_CHUNK and len(buf) + len(para) + 2 <= MAX_CHUNK:
            buf = f"{buf}\n\n{para}".strip()
        else:
            if buf:
                para = f"{buf}\n\n{para}" if len(buf) < MIN_CHUNK and len(buf) + len(para) + 2 <= MAX_CHUNK else para
                if para.startswith(buf):
                    buf = ""
                else:
                    chunks.append(buf)
                    buf = ""
            chunks.append(para)
    if buf:
        chunks.append(buf)
    return chunks


async def ingest_document(s: AsyncSession, title: str, content: str) -> KnowledgeDoc:
    title = clean_text(title)
    content = clean_text(content, multiline=True)
    if not 3 <= len(title) <= 160:
        raise ValidationFailed("Judul dokumen 3-160 karakter", details={"field": "title"})
    if not 20 <= len(content) <= 50_000:
        raise ValidationFailed("Isi dokumen 20-50.000 karakter", details={"field": "content"})
    doc = await s.scalar(select(KnowledgeDoc).where(KnowledgeDoc.title == title))
    if doc is None:
        doc = KnowledgeDoc(title=title, content=content)
        s.add(doc)
        await s.flush()
    else:
        await s.execute(delete(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id))
        doc.content = content
    for piece in chunk_text(content):
        toks = tokenize(piece)
        if toks:
            s.add(KnowledgeChunk(doc_id=doc.id, text=piece, tokens=sorted(set(toks))))
    await s.flush()
    return doc


@dataclass
class Hit:
    score: float
    text: str
    doc_title: str
    product_id: int | None = None
    product_name: str | None = None


# Pertanyaan umum "apa saja yang dijual": dijawab dengan daftar produk, bukan dicocokkan ke satu produk.
_LIST_INTENT = re.compile(
    r"\b(apa\s+(saja|aja)\s+(produk|paket|layanan|jasa|barang|yang\s+(ada|dijual|tersedia))|ada\s+apa\s+(saja|aja)|"
    r"jual(an)?\s+apa|(apa|yang)\s+dijual|daftar(nya)?\s+(produk|paket|layanan|jasa|harga|barang)|list(nya)?\s+(produk|paket|harga)|"
    r"price\s*list|pricelist|katalog(nya)?|semua\s+(produk|paket|layanan|jasa)|"
    r"(produk|paket|layanan|jasa|barang)(nya)?\s+(apa|yang\s+(ada|tersedia|dijual))|lihat\s+(produk|katalog|paket)|tersedia\s+apa)\b",
    re.IGNORECASE,
)


def is_catalog_question(question: str) -> bool:
    return bool(_LIST_INTENT.search(question))


async def catalog_listing(s: AsyncSession, limit: int = 12) -> str | None:
    products = await list_products(s, limit + 1)
    if not products:
        return None
    lines = ["🛍️ Produk yang tersedia:"]
    for i, p in enumerate(products[:limit], 1):
        lines.append(f"{i}. {kind_emoji(p.kind)} {p.one_line()}")
    if len(products) > limit:
        lines.append("➕ ...dan lainnya di menu Katalog.")
    lines.append("👉 Buka menu Katalog atau tombol Mini App untuk memesan. Tanya nama produknya bila ingin detail.")
    return "\n".join(lines)


async def retrieve(s: AsyncSession, question: str, k: int = 3) -> list[Hit]:
    q = set(tokenize(question))
    if not q:
        return []
    rows = (await s.scalars(select(KnowledgeChunk))).all()
    docs = {d.id: d.title for d in (await s.scalars(select(KnowledgeDoc))).all()}
    hits: list[Hit] = []
    candidates: list[tuple[set[str], str, str, int | None, str | None]] = [
        (set(ch.tokens), ch.text, docs.get(ch.doc_id, ""), None, None) for ch in rows
    ]
    # Katalog produk aktif ikut dibaca, supaya pertanyaan harga/isi produk terjawab tanpa admin menulis FAQ.
    for p in await list_products(s):
        text = p.snippet()
        # Cocokkan hanya dengan nama dan deskripsi: kata "harga" di label tidak boleh membuat semua produk ikut cocok.
        toks = set(tokenize(f"{p.name}. {p.intro}"))
        if toks:
            candidates.append((toks, text, "Katalog produk", p.id, p.name))
    for ct, text, title, pid, pname in candidates:
        inter = len(q & ct)
        if inter:
            score = inter / math.sqrt(len(q) * len(ct))
            hits.append(Hit(score=score, text=text, doc_title=title, product_id=pid, product_name=pname))
    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:k]


class LLM(Protocol):
    async def complete(self, system: str, user: str, max_tokens: int) -> str: ...


class LLMUnavailable(Exception):
    """Model menolak (refusal), kehabisan token sebelum menjawab, atau mengembalikan teks kosong."""


class AnthropicLLM:
    """Adaptor tipis di atas SDK resmi `anthropic`. Thinking Claude Opus 5.5 selalu aktif dan memakai
    jatah max_tokens, jadi batasnya dibuat longgar dan effort diturunkan ke `low` untuk FAQ pendek."""

    def __init__(self, api_key: str | None = None, model: str = "claude-opus-5-5", *, timeout: float = 20.0, client=None):
        if client is None:
            import anthropic

            client = anthropic.AsyncAnthropic(api_key=api_key, timeout=timeout, max_retries=1)
        self._client = client
        self._model = model

    async def complete(self, system: str, user: str, max_tokens: int) -> str:
        response = await self._client.messages.create(
            model=self._model,
            max_tokens=max(max_tokens, 2000),
            output_config={"effort": "low"},
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        if response.stop_reason == "refusal":
            raise LLMUnavailable("refusal")
        text = "".join(block.text for block in response.content if block.type == "text").strip()
        if not text:
            raise LLMUnavailable(f"empty ({response.stop_reason})")
        return text


def build_llm(settings: Settings) -> LLM | None:
    if settings.ai_provider == "anthropic":
        return AnthropicLLM(settings.anthropic_api_key.get_secret_value(), settings.ai_model, timeout=settings.ai_timeout_seconds)
    if settings.ai_provider == "orchestrated":
        from app.services.llm_providers import build_chain

        return build_chain(
            order=settings.ai_chain_names,
            keys={"nim": settings.nim_api_key.get_secret_value(), "gemini": settings.gemini_api_key.get_secret_value(), "groq": settings.groq_api_key.get_secret_value()},
            models={"nim": [settings.nim_model], "gemini": [settings.gemini_model], "groq": settings.groq_model_list},
            timeout=settings.ai_timeout_seconds,
        )
    return None


def _system_prompt(persona: Persona | None = None) -> str:
    from app.services.persona import default_persona

    return compile_system_prompt(persona or default_persona())


def _neutralize(text: str) -> str:
    return text.replace("<", "‹").replace(">", "›")


@dataclass
class Action:
    """Tombol yang menyertai jawaban: kind "cb" (callback bot) atau "web" (buka mini app)."""

    kind: str
    text: str
    data: str = ""


@dataclass
class AIAnswer:
    text: str
    handoff: bool
    ticket_id: int | None = None
    score: float = 0.0
    source: str | None = None
    actions: list[Action] = field(default_factory=list)


_GREETING = re.compile(
    r"^(halo|hallo|hai|hi|hello|hey|pagi|siang|sore|malam|selamat\s+(pagi|siang|sore|malam)|assalamu\W?alaikum|permisi|p|ping|tes|test)\b[^?]{0,25}$",
    re.IGNORECASE,
)
_THANKS = re.compile(
    r"^(.{0,12})(terima\s*kasih|makasih|thanks|thank\s+you|thx|mantap|sip|siap|ok|oke|okey|baik)\b[^?]{0,20}$", re.IGNORECASE
)
_ORDERS_INTENT = re.compile(
    r"\b(pesanan\s+saya|pesananku|cek\s+pesanan|status\s+(pesanan|order)|riwayat\s+(pesanan|order)|order\s+saya|lacak\s+pesanan)\b",
    re.IGNORECASE,
)
_MENU_INTENT = re.compile(r"\b(menu|mini\s*app|miniapp|buka\s+toko|mau\s+belanja)\b", re.IGNORECASE)


def main_actions() -> list[Action]:
    return [Action("web", "🚀 Buka Mini App"), Action("cb", "🛍️ Katalog produk", "cat"), Action("cb", "📦 Pesanan saya", "orders")]


def smalltalk_answer(question: str, settings: Settings) -> AIAnswer | None:
    """Sapaan, terima kasih, 'pesanan saya', dan 'menu' dijawab langsung dengan tombol, tanpa tiket ke admin."""
    q = question.strip()
    name = settings.store_name
    if _GREETING.match(q):
        return AIAnswer(
            f"👋 Halo! Saya asisten {name} 🤖. Saya bisa bantu lihat produk dan harga, cek stok, atau menjawab pertanyaan Anda. "
            "Cukup ketik langsung, atau pilih tombol di bawah 👇", False, None, 1.0, "Sapaan", main_actions())
    if _ORDERS_INTENT.search(q):
        return AIAnswer(
            "📦 Status pesanan bisa dilihat di Pesanan saya. Pembayaran QRIS dikonfirmasi admin, dan produk dikirim ke chat ini begitu terkonfirmasi.",
            False, None, 1.0, "Pesanan", [Action("cb", "📦 Pesanan saya", "orders"), Action("web", "🚀 Buka Mini App")])
    if len(q) <= 40 and _MENU_INTENT.search(q):
        return AIAnswer("✨ Ini pintasan yang bisa Anda pakai:", False, None, 1.0, "Menu", main_actions())
    if len(q) <= 40 and _THANKS.match(q):
        return AIAnswer("😊 Sama-sama! Kalau ada yang ingin ditanyakan lagi, ketik saja.", False, None, 1.0, "Terima kasih", [])
    return None


def product_actions(products: list[tuple[int, str]]) -> list[Action]:
    acts = [Action("cb", f"🔍 Lihat {name}"[:60], f"p:{pid}:1") for pid, name in products[:6]]
    return acts + [Action("web", "🚀 Buka Mini App")]


def _normalize_question(question: str, max_chars: int) -> str:
    if not isinstance(question, str):
        raise ValidationFailed("Pertanyaan harus berupa teks")
    q = clean_text(question)
    if len(q) < 3:
        raise ValidationFailed("Pertanyaan terlalu pendek")
    return q[:max_chars]


async def _open_ticket(s: AsyncSession, user: User, question: str, now: datetime) -> Ticket:
    existing = await s.scalar(
        select(Ticket).where(
            Ticket.user_id == user.id,
            Ticket.status == "open",
            func.lower(Ticket.question) == question.lower(),
            Ticket.created_at > now - timedelta(minutes=10),
        )
    )
    if existing:
        return existing
    open_count = await s.scalar(select(func.count(Ticket.id)).where(Ticket.user_id == user.id, Ticket.status == "open"))
    if (open_count or 0) >= MAX_OPEN_TICKETS:
        raise ConflictError("Anda punya terlalu banyak pertanyaan yang belum dijawab admin", code="too_many_tickets")
    ticket = Ticket(user_id=user.id, question=question, status="open", created_at=now)
    ticket.user = user
    s.add(ticket)
    await s.flush()
    return ticket


async def answer_question(
    s: AsyncSession, settings: Settings, user: User, question: str, *, llm: LLM | None = None, now: datetime | None = None
) -> AIAnswer:
    now = now or utcnow()
    if user.is_banned:
        raise Forbidden("Akun Anda tidak dapat menggunakan asisten")
    q = _normalize_question(question, settings.ai_max_question_chars)
    persona = await load_persona(s)
    if should_escalate(persona, q):  # pemicu eskalasi: langsung ke manusia, tanpa memanggil model
        ticket = await _open_ticket(s, user, q, now)
        return AIAnswer(persona.handoff_text, True, ticket.id, 0.0)
    small = smalltalk_answer(q, settings)
    if small is not None:
        return small
    if is_catalog_question(q):
        listing = await catalog_listing(s)
        if listing:
            facts = await list_products(s, 12)
            return AIAnswer(listing, False, None, 1.0, "Katalog produk", product_actions([(f.id, f.name) for f in facts]))
    hits = await retrieve(s, q)
    if not hits or hits[0].score < settings.ai_min_score:
        ticket = await _open_ticket(s, user, q, now)
        return AIAnswer(persona.handoff_text, True, ticket.id, hits[0].score if hits else 0.0)
    best = hits[0]
    text = best.text
    raw = await _llm_answer(llm, persona, hits, q, await _products_for(s, q))
    if raw == UNKNOWN:
        ticket = await _open_ticket(s, user, q, now)
        return AIAnswer(persona.handoff_text, True, ticket.id, best.score)
    if raw:
        text = raw
    actions = product_actions([(best.product_id, best.product_name)]) if best.product_id else []
    return AIAnswer(text[:MAX_ANSWER], False, None, best.score, best.doc_title, actions)


async def _products_for(s: AsyncSession, question: str) -> str | None:
    """Data produk terkini hanya dikirim ke model untuk pertanyaan yang menyangkut produk, harga, atau stok."""
    if not is_product_question(question):
        return None
    return facts_block(await list_products(s))


async def _llm_answer(llm: LLM | None, persona: Persona, hits: list[Hit], q: str, products: str | None = None) -> str | None:
    """Jawaban model, `UNKNOWN` bila model tidak tahu, atau None bila model gagal atau jawabannya dibuang."""
    if llm is None:
        return None
    context = "\n---\n".join(h.text for h in hits)
    if products:
        context = f"{products}\n---\n{context}"
    user_msg = f"<konteks>\n{_neutralize(context)}\n</konteks>\n<pertanyaan>\n{_neutralize(q)}\n</pertanyaan>\n{reminder(persona)}"
    try:
        raw = clean_text(await llm.complete(compile_system_prompt(persona), user_msg, 400), multiline=True)
    except Exception as exc:
        log.warning("LLM gagal, memakai jawaban ekstraktif: %s", type(exc).__name__)
        return None
    if raw.strip() == UNKNOWN:
        return UNKNOWN
    if raw and SENTINEL not in raw:
        return raw
    log.warning("Jawaban LLM dibuang (kosong atau bocor prompt)")
    return None


@dataclass
class Preview:
    answer: str
    mode: str  # llm | extractive | handoff
    reason: str
    source: str | None = None
    score: float = 0.0


async def preview_answer(s: AsyncSession, settings: Settings, persona: Persona, question: str, *, llm: LLM | None) -> Preview:
    """Uji coba persona dari dasbor: sama dengan jalur nyata tetapi tanpa membuka tiket atau efek samping."""
    q = _normalize_question(question, settings.ai_max_question_chars)
    if should_escalate(persona, q):
        return Preview(persona.handoff_text, "handoff", "Cocok dengan pemicu eskalasi, diteruskan ke admin.")
    hits = await retrieve(s, q)
    if not hits or hits[0].score < settings.ai_min_score:
        return Preview(persona.handoff_text, "handoff", "Tidak ada jawaban di basis pengetahuan, diteruskan ke admin.", None, hits[0].score if hits else 0.0)
    best = hits[0]
    raw = await _llm_answer(llm, persona, hits, q, await _products_for(s, q))
    if raw == UNKNOWN:
        return Preview(persona.handoff_text, "handoff", "Model menilai konteks tidak cukup, diteruskan ke admin.", best.doc_title, best.score)
    if raw:
        return Preview(raw[:MAX_ANSWER], "llm", "Dijawab model sesuai persona.", best.doc_title, best.score)
    why = "Model AI belum aktif (AI_PROVIDER), persona tidak berpengaruh pada kutipan." if llm is None else "Model gagal menjawab, memakai kutipan basis pengetahuan."
    return Preview(best.text[:MAX_ANSWER], "extractive", why, best.doc_title, best.score)


async def answer_ticket(s: AsyncSession, ticket_id: int, answer: str) -> Ticket:
    from app.errors import InvalidTransition, NotFoundError

    ticket = await s.scalar(select(Ticket).where(Ticket.id == ticket_id).with_for_update(of=Ticket))
    if ticket is None:
        raise NotFoundError("Tiket tidak ditemukan")
    if ticket.status != "open":
        raise InvalidTransition("Tiket sudah dijawab")
    answer = clean_text(answer, multiline=True)
    if not 2 <= len(answer) <= 2000:
        raise ValidationFailed("Jawaban 2-2000 karakter")
    ticket.answer = answer
    ticket.status = "answered"
    ticket.answered_at = utcnow()
    return ticket


async def update_document(s: AsyncSession, doc_id: int, title: str, content: str) -> KnowledgeDoc:
    """Ubah judul dan isi dokumen yang ada (berbeda dari ingest_document yang mencocokkan judul)."""
    title = clean_text(title)
    content = clean_text(content, multiline=True)
    if not 3 <= len(title) <= 160:
        raise ValidationFailed("Judul dokumen 3-160 karakter", details={"field": "title"})
    if not 20 <= len(content) <= 50_000:
        raise ValidationFailed("Isi dokumen 20-50.000 karakter", details={"field": "content"})
    doc = await s.get(KnowledgeDoc, doc_id)
    if doc is None:
        raise NotFoundError("Dokumen tidak ditemukan")
    clash = await s.scalar(select(KnowledgeDoc.id).where(KnowledgeDoc.title == title, KnowledgeDoc.id != doc_id))
    if clash is not None:
        raise ConflictError("Sudah ada dokumen lain dengan judul itu")
    await s.execute(delete(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id))
    doc.title = title
    doc.content = content
    for piece in chunk_text(content):
        toks = tokenize(piece)
        if toks:
            s.add(KnowledgeChunk(doc_id=doc.id, text=piece, tokens=sorted(set(toks))))
    await s.flush()
    return doc
