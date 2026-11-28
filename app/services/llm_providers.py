"""Orkestrasi LLM: NVIDIA NIM, Gemini, dan Groq dicoba berurutan; yang kena limit atau gagal dilewati sementara.

Ketiganya bicara dialek OpenAI `/chat/completions`, jadi satu adaptor cukup. Basis URL dikunci di kode
(bukan dari input pengguna) supaya kunci API tidak bisa diarahkan ke host lain.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Callable

import httpx

from app.services.ai import LLM, LLMUnavailable

log = logging.getLogger("llm")

BASE_URLS = {
    "nim": "https://integrate.api.nvidia.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "groq": "https://api.groq.com/openai/v1",
}
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)

COOLDOWN_RATE_LIMIT = 60.0      # dipakai bila server tidak memberi Retry-After
COOLDOWN_TRANSIENT = 15.0       # galat server atau jaringan
COOLDOWN_MISCONFIG = 600.0      # kunci salah atau model tidak ada: jangan dicoba tiap pertanyaan
MAX_COOLDOWN = 900.0


class ProviderSkipped(Exception):
    """Penyedia ini gagal untuk permintaan ini. `cooldown` detik ke depan akan dilewati."""

    def __init__(self, reason: str, cooldown: float):
        super().__init__(reason)
        self.reason = reason
        self.cooldown = cooldown


class OpenAICompatLLM:
    def __init__(self, base_url: str, api_key: str, model: str, *, timeout: float = 20.0, client: httpx.AsyncClient | None = None):
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._key = api_key
        self._model = model
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def complete(self, system: str, user: str, max_tokens: int) -> str:
        body = {
            "model": self._model,
            # model bernalar memakai jatah token untuk berpikir; batas dibuat longgar lalu <think> dibuang
            "max_tokens": max(max_tokens, 1500),
            "temperature": 0.2,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        try:
            r = await self._client.post(self._url, json=body, headers={"Authorization": f"Bearer {self._key}"})
        except httpx.TimeoutException as exc:
            raise ProviderSkipped("timeout", COOLDOWN_TRANSIENT) from exc
        except httpx.HTTPError as exc:
            raise ProviderSkipped(f"network:{type(exc).__name__}", COOLDOWN_TRANSIENT) from exc
        if r.status_code == 429:
            raise ProviderSkipped("rate_limited", _retry_after(r))
        if r.status_code in (401, 403):
            raise ProviderSkipped(f"auth:{r.status_code}", COOLDOWN_MISCONFIG)
        if r.status_code in (400, 404, 422):
            raise ProviderSkipped(f"bad_request:{r.status_code}", COOLDOWN_MISCONFIG)
        if r.status_code >= 500 or r.status_code in (408, 409):
            raise ProviderSkipped(f"server:{r.status_code}", COOLDOWN_TRANSIENT)
        if r.status_code != 200:
            raise ProviderSkipped(f"http:{r.status_code}", COOLDOWN_TRANSIENT)
        try:
            choice = r.json()["choices"][0]
            text = choice["message"].get("content") or ""
            finish = choice.get("finish_reason")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMUnavailable("malformed_response") from exc
        text = _THINK_RE.sub("", text).strip()
        if finish == "content_filter":
            raise LLMUnavailable("content_filter")
        if not text:
            raise LLMUnavailable(f"empty ({finish})")
        return text


def _retry_after(r: httpx.Response) -> float:
    raw = r.headers.get("retry-after")
    try:
        return min(max(float(raw), 1.0), MAX_COOLDOWN) if raw else COOLDOWN_RATE_LIMIT
    except ValueError:
        return COOLDOWN_RATE_LIMIT


@dataclass
class _Slot:
    name: str
    llm: LLM
    blocked_until: float = 0.0
    last_reason: str = ""


@dataclass
class FallbackLLM:
    """Coba penyedia sesuai urutan. Yang sedang cooldown dilewati; bila semuanya gagal, `LLMUnavailable`
    dilempar sehingga layanan AI turun ke jawaban kutipan basis pengetahuan."""

    slots: list[_Slot]
    clock: Callable[[], float] = field(default=time.monotonic)

    @property
    def names(self) -> list[str]:
        return [s.name for s in self.slots]

    async def complete(self, system: str, user: str, max_tokens: int) -> str:
        now = self.clock()
        ready = [s for s in self.slots if s.blocked_until <= now]
        # semua sedang cooldown: coba yang paling cepat pulih daripada langsung menyerah
        candidates = ready or [min(self.slots, key=lambda s: s.blocked_until)]
        failures: list[str] = []
        for slot in candidates:
            try:
                text = await slot.llm.complete(system, user, max_tokens)
                slot.last_reason = ""
                return text
            except ProviderSkipped as exc:
                slot.blocked_until = self.clock() + exc.cooldown
                slot.last_reason = exc.reason
                failures.append(f"{slot.name}:{exc.reason}")
                log.warning("LLM %s dilewati (%s), cooldown %.0f detik", slot.name, exc.reason, exc.cooldown)
            except LLMUnavailable as exc:
                slot.last_reason = str(exc)
                failures.append(f"{slot.name}:{exc}")
                log.warning("LLM %s tidak memberi jawaban (%s)", slot.name, exc)
            except Exception as exc:  # galat tak terduga di satu penyedia tidak boleh mematikan yang lain
                slot.blocked_until = self.clock() + COOLDOWN_TRANSIENT
                slot.last_reason = type(exc).__name__
                failures.append(f"{slot.name}:{type(exc).__name__}")
                log.warning("LLM %s galat tak terduga: %s", slot.name, type(exc).__name__)
        raise LLMUnavailable("semua penyedia gagal: " + ", ".join(failures))


def build_chain(*, order: list[str], keys: dict[str, str], models: dict[str, list[str]], timeout: float = 20.0) -> FallbackLLM | None:
    slots: list[_Slot] = []
    for name in order:
        key = keys.get(name, "")
        if name not in BASE_URLS or not key:
            if name in BASE_URLS:
                log.info("Penyedia %s dilewati: kunci API kosong", name)
            continue
        for model in models.get(name, []):
            slots.append(_Slot(f"{name}/{model}", OpenAICompatLLM(BASE_URLS[name], key, model, timeout=timeout)))
    return FallbackLLM(slots) if slots else None
