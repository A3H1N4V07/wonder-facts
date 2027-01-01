import json

import httpx
import pytest

from wonderfacts.config import settings
from wonderfacts.llm import LLM, ModelError, QuotaExhausted

MODELS = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]


def client(handler):
    return LLM(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "cache_dir", tmp_path)


def answer(text, **usage):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}], "usage": usage})


async def test_cost_counts_thinking_and_survives_the_cache():
    llm, calls = client(lambda r: answer('{"a": 1}', prompt_tokens=1000, completion_tokens=10, total_tokens=1100)), []
    for _ in range(2):
        out, _ = await llm.json("x", MODELS, "hi", calls)
        assert out == {"a": 1}
    assert calls[0].output_tokens == 100 and calls[0].cost_usd == pytest.approx((1000 * .25 + 100 * 1.5) / 1e6)
    assert calls[1].cached and calls[1].cost_usd == calls[0].cost_usd


async def test_falls_back_when_a_daily_quota_is_gone():
    def handler(r):
        if json.loads(r.content)["model"] == MODELS[0]:
            return httpx.Response(429, text="quota GenerateRequestsPerDay")
        return answer('{"ok": true}')
    out, model = await client(handler).json("x", MODELS, "hi", [])
    assert out["ok"] and model == MODELS[1]
    with pytest.raises(QuotaExhausted):
        await client(handler).json("x", MODELS[:1], "hi", [])


async def test_a_cut_off_answer_is_an_error_not_a_short_answer():
    calls = []
    with pytest.raises(ModelError):
        await client(lambda r: answer('{"results":[{"id":"C1"},{"id":"C2"')).json("x", MODELS[:1], "hi", calls)
    assert len(calls) == 2 and not calls[1].cached      # tried twice, never cached
