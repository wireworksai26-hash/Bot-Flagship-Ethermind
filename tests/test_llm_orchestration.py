import json

import httpx
import pytest

from app.config import load_settings
from app.models import User
from app.services.ai import LLMUnavailable, answer_question, build_llm, ingest_document
from app.services.llm_providers import BASE_URLS, FallbackLLM, OpenAICompatLLM, _Slot, build_chain
from tests.conftest import make_settings


def ok(text="Jawaban", finish="stop"):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": finish}]})


def adapter(handler, model="m"):
    return OpenAICompatLLM("https://x.test/v1", "KEY", model, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def chain(*handlers, clock=None):
    slots = [_Slot(f"p{i}", adapter(h)) for i, h in enumerate(handlers)]
    return FallbackLLM(slots, clock or Clock())


async def test_request_shape_and_bearer_key():
    seen = {}

    def h(req):
        seen["url"], seen["auth"], seen["body"] = str(req.url), req.headers["authorization"], json.loads(req.content)
        return ok("Halo")

    assert await adapter(h, "qwen/qwen3-32b").complete("SIS", "USR", 400) == "Halo"
    b = seen["body"]
    assert seen["url"] == "https://x.test/v1/chat/completions" and seen["auth"] == "Bearer KEY"
    assert b["model"] == "qwen/qwen3-32b" and b["max_tokens"] >= 1500
    assert b["messages"] == [{"role": "system", "content": "SIS"}, {"role": "user", "content": "USR"}]


async def test_think_blocks_are_stripped():
    assert await adapter(lambda r: ok("<think>rahasia\nbanyak</think>Jawaban akhir")).complete("s", "u", 400) == "Jawaban akhir"


@pytest.mark.parametrize(
    "resp",
    [ok(""), ok("<think>x</think>"), ok("x", "content_filter"), httpx.Response(200, json={"oops": 1}), httpx.Response(200, text="bukan json")],
    ids=["empty", "only-think", "content-filter", "no-choices", "not-json"],
)
async def test_unusable_answer_raises_unavailable(resp):
    with pytest.raises(LLMUnavailable):
        await adapter(lambda r: resp).complete("s", "u", 400)


async def test_rate_limit_falls_through_to_next_provider_and_cools_down():
    calls = {"a": 0, "b": 0}

    def a(req):
        calls["a"] += 1
        return httpx.Response(429, headers={"retry-after": "30"}, json={})

    def b(req):
        calls["b"] += 1
        return ok("dari B")

    clock = Clock()
    llm = chain(a, b, clock=clock)
    assert await llm.complete("s", "u", 400) == "dari B"
    assert await llm.complete("s", "u", 400) == "dari B"
    assert calls == {"a": 1, "b": 2}, "penyedia yang kena limit tidak dicoba lagi selama cooldown"
    clock.t += 31
    await llm.complete("s", "u", 400)
    assert calls["a"] == 2, "setelah cooldown dicoba lagi"


@pytest.mark.parametrize("status", [401, 403, 404, 400, 500, 503])
async def test_other_failures_fall_through(status):
    llm = chain(lambda r: httpx.Response(status, json={}), lambda r: ok("cadangan"))
    assert await llm.complete("s", "u", 400) == "cadangan"


async def test_network_error_and_timeout_fall_through():
    def boom(req):
        raise httpx.ConnectError("down")

    def slow(req):
        raise httpx.ReadTimeout("lambat")

    assert await chain(boom, slow, lambda r: ok("ketiga")).complete("s", "u", 400) == "ketiga"


async def test_empty_answer_tries_next_without_cooldown():
    n = {"a": 0}

    def a(req):
        n["a"] += 1
        return ok("")

    llm = chain(a, lambda r: ok("B"))
    await llm.complete("s", "u", 400)
    await llm.complete("s", "u", 400)
    assert n["a"] == 2


async def test_all_failed_raises_and_all_cooling_down_still_retries_soonest():
    n = {"a": 0}

    def a(req):
        n["a"] += 1
        return httpx.Response(429, headers={"retry-after": "10"}, json={})

    llm = chain(a, lambda r: httpx.Response(429, headers={"retry-after": "50"}, json={}))
    with pytest.raises(LLMUnavailable):
        await llm.complete("s", "u", 400)
    with pytest.raises(LLMUnavailable):
        await llm.complete("s", "u", 400)
    assert n["a"] == 2, "saat semua cooldown, yang paling cepat pulih tetap dicoba"


def test_build_chain_skips_providers_without_keys_and_expands_groq_models():
    llm = build_chain(
        order=["nim", "gemini", "groq", "bogus"],
        keys={"nim": "", "gemini": "g", "groq": "q"},
        models={"nim": ["n"], "gemini": ["gemini-3.8-flash"], "groq": ["openai/gpt-oss-120b", "qwen/qwen3-32b"]},
    )
    assert llm.names == ["gemini/gemini-3.8-flash", "groq/openai/gpt-oss-120b", "groq/qwen/qwen3-32b"]
    assert build_chain(order=["nim"], keys={}, models={"nim": ["n"]}) is None
    assert all(u.startswith("https://") for u in BASE_URLS.values())


def test_settings_orchestrated_requires_a_key_and_valid_chain(tmp_path):
    with pytest.raises(Exception):
        load_settings(_env_file=None, ai_provider="orchestrated")
    with pytest.raises(Exception):
        load_settings(_env_file=None, ai_provider="orchestrated", groq_api_key="k", ai_chain="nim,evil")
    s = make_settings(tmp_path, ai_provider="orchestrated", groq_api_key="gsk_x")
    llm = build_llm(s)
    assert isinstance(llm, FallbackLLM) and llm.names == ["groq/openai/gpt-oss-120b", "groq/qwen/qwen3-32b"]
    assert s.ai_chain_names == ["nim", "gemini", "groq"] and s.nim_model.startswith("nvidia/") and s.gemini_model == "gemini-3.8-flash"


async def test_answer_uses_fallback_then_extractive_when_everything_fails(db, settings, seeded):
    kb = "Jam operasional kami Senin sampai Jumat pukul 09.00 sampai 17.00 WIB.\n\nProduk dikirim otomatis setelah pembayaran terkonfirmasi."
    async with db.begin() as s:
        await ingest_document(s, "FAQ", kb)

    async def ask(llm):
        async with db.begin() as s:
            return await answer_question(s, settings, await s.get(User, 1), "Jam operasional toko kapan?", llm=llm)

    good = await ask(chain(lambda r: httpx.Response(429, json={}), lambda r: ok("Kami buka Senin-Jumat.")))
    assert good.text == "Kami buka Senin-Jumat." and not good.handoff
    degraded = await ask(chain(lambda r: httpx.Response(429, json={}), lambda r: httpx.Response(500, json={})))
    assert not degraded.handoff and "09.00" in degraded.text


async def test_api_key_never_appears_in_exception_text():
    with pytest.raises(LLMUnavailable) as e:
        await chain(lambda r: httpx.Response(500, json={"echo": "KEY"})).complete("s", "u", 400)
    assert "KEY" not in str(e.value)
