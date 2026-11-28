import json

import anthropic
import httpx2 as httpx
import pytest

from app.config import ConfigError, load_settings
from app.models import User
from app.services.ai import AnthropicLLM, LLMUnavailable, answer_question, build_llm, ingest_document
from tests.conftest import make_settings

KB = "Jam operasional kami Senin sampai Jumat pukul 09.00 sampai 17.00 WIB.\n\nProduk dikirim otomatis setelah pembayaran terkonfirmasi."


def message(text="Jawaban dari model", stop="end_turn", content=None):
    return {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": content if content is not None else [{"type": "text", "text": text}],
        "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5},
    }


def llm_with(handler, model="claude-opus-5-5"):
    client = anthropic.AsyncAnthropic(
        api_key="sk-ant-test", max_retries=0, http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx.MockTransport(handler))
    )
    return AnthropicLLM(model=model, client=client)


async def test_request_shape_uses_official_sdk_and_safe_limits():
    seen = {}

    def handler(request):
        seen["url"], seen["body"], seen["headers"] = str(request.url), json.loads(request.content), request.headers
        return httpx.Response(200, json=message("Kami buka Senin-Jumat."))

    text = await llm_with(handler).complete("SISTEM", "<pertanyaan>x</pertanyaan>", 400)
    body = seen["body"]
    assert text == "Kami buka Senin-Jumat." and seen["url"].endswith("/v1/messages")
    assert body["model"] == "claude-opus-5-5" and body["system"] == "SISTEM"
    assert body["max_tokens"] >= 2000, "thinking Opus 5.5 memakai jatah max_tokens"
    assert body["output_config"] == {"effort": "low"} and "thinking" not in body and "temperature" not in body
    assert body["messages"] == [{"role": "user", "content": "<pertanyaan>x</pertanyaan>"}]
    assert "sk-ant-test" in (seen["headers"].get("x-api-key") or seen["headers"].get("authorization", ""))


async def test_thinking_and_text_blocks_only_text_is_returned():
    content = [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": "A"}, {"type": "text", "text": "B"}]
    assert await llm_with(lambda r: httpx.Response(200, json=message(content=content))).complete("s", "u", 400) == "AB"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json=message(content=[], stop="refusal")),
        httpx.Response(200, json=message(content=[{"type": "thinking", "thinking": "", "signature": "s"}], stop="max_tokens")),
        httpx.Response(200, json=message(text="   ")),
    ],
    ids=["refusal", "token-exhausted-no-text", "blank"],
)
async def test_unusable_responses_raise_llm_unavailable(response):
    with pytest.raises(LLMUnavailable):
        await llm_with(lambda r: response).complete("s", "u", 400)


@pytest.mark.parametrize("status", [401, 429, 500, 529])
async def test_http_errors_surface_as_sdk_exceptions(status):
    body = {"type": "error", "error": {"type": "api_error", "message": "x"}}
    with pytest.raises(anthropic.APIStatusError):
        await llm_with(lambda r: httpx.Response(status, json=body)).complete("s", "u", 400)


async def _ask(db, settings, llm, question="Jam operasional toko kapan?"):
    async with db.begin() as s:
        await ingest_document(s, "FAQ", KB)
    async with db.begin() as s:
        user = await s.get(User, 1)
        return await answer_question(s, settings, user, question, llm=llm)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json=message(content=[], stop="refusal")),
        httpx.Response(500, json={"type": "error", "error": {"type": "api_error", "message": "x"}}),
        httpx.Response(401, json={"type": "error", "error": {"type": "authentication_error", "message": "x"}}),
    ],
    ids=["refusal", "server-error", "bad-key"],
)
async def test_answer_degrades_to_knowledge_base_when_llm_fails(db, settings, seeded, response):
    ans = await _ask(db, settings, llm_with(lambda r: response))
    assert not ans.handoff and "09.00" in ans.text


async def test_answer_uses_model_text_when_it_succeeds(db, settings, seeded):
    ans = await _ask(db, settings, llm_with(lambda r: httpx.Response(200, json=message("Kami buka Senin-Jumat jam 9 sampai 17."))))
    assert ans.text.startswith("Kami buka")


async def test_model_replying_unknown_creates_ticket(db, settings, seeded):
    ans = await _ask(db, settings, llm_with(lambda r: httpx.Response(200, json=message("TIDAK_TAHU"))))
    assert ans.handoff and ans.ticket_id


def test_build_llm_wires_settings(tmp_path):
    assert build_llm(make_settings(tmp_path)) is None
    s = make_settings(tmp_path, ai_provider="anthropic", anthropic_api_key="sk-ant-x", ai_model="claude-haiku-5-5")
    llm = build_llm(s)
    assert isinstance(llm, AnthropicLLM) and llm._model == "claude-haiku-5-5"
    with pytest.raises(ConfigError):
        load_settings(_env_file=None, ai_provider="anthropic")


def test_default_model_is_opus_5_5():
    assert load_settings(_env_file=None).ai_model == "claude-opus-5-5"
