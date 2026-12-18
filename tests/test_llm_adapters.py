from __future__ import annotations

import pytest

from neon_eval.adapters.llm import (
    PRICES,
    CostCapError,
    LiveCallError,
    OpenAIAdapter,
    Price,
    XAIAdapter,
)

PRICES_T = {"m": Price(2.0, 10.0, "test")}


class FakeTransport:
    def __init__(self, prompt=100, completion=50, text="hello"):
        self.calls = []
        self.prompt, self.completion, self.text = prompt, completion, text

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, headers, body))
        return {
            "choices": [{"message": {"content": self.text}}],
            "usage": {"prompt_tokens": self.prompt, "completion_tokens": self.completion},
        }


def test_cap_is_required():
    for bad in (None, 0, -1):
        with pytest.raises(LiveCallError, match="cap"):
            OpenAIAdapter("m", bad, prices=PRICES_T)


def test_unpriced_model_is_refused():
    with pytest.raises(LiveCallError, match="no price"):
        XAIAdapter("unknown-model", 1.0)


def test_known_prices_come_from_public_repos():
    assert PRICES["gpt-6.2-sol"].input_per_m == 2.0
    assert PRICES["grok-4.7"].output_per_m == 6.0


def test_openai_request_shape_and_cost():
    t = FakeTransport()
    a = OpenAIAdapter("m", 1.0, prices=PRICES_T, transport=t, api_key="test-key")
    text, usage = a.complete([{"role": "user", "content": "hi"}], max_tokens=100)
    url, headers, body = t.calls[0]
    assert url == "https://api.openai.com/v1/chat/completions"
    assert headers["Authorization"] == "Bearer test-key"
    assert body["model"] == "m" and body["max_tokens"] == 100
    assert text == "hello"
    expected = 100 / 1e6 * 2.0 + 50 / 1e6 * 10.0
    assert usage["cost_usd"] == pytest.approx(expected)
    assert a.spent_usd == pytest.approx(expected)
    assert a.calls == 1


def test_xai_endpoint_and_env_key(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "env-key")
    t = FakeTransport()
    a = XAIAdapter("m", 1.0, prices=PRICES_T, transport=t)
    a.complete([{"role": "user", "content": "hi"}])
    assert t.calls[0][0] == "https://api.x.ai/v1/chat/completions"
    assert t.calls[0][1]["Authorization"] == "Bearer env-key"


def test_missing_key_refuses_before_sending(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    t = FakeTransport()
    a = OpenAIAdapter("m", 1.0, prices=PRICES_T, transport=t)
    with pytest.raises(LiveCallError, match="OPENAI_API_KEY"):
        a.complete([{"role": "user", "content": "hi"}])
    assert t.calls == []


def test_cap_blocks_request_before_sending():
    t = FakeTransport()
    # worst case for max_tokens=600 at $10/1M is $0.006, above a $0.001 cap
    a = OpenAIAdapter("m", 0.001, prices=PRICES_T, transport=t, api_key="k")
    with pytest.raises(CostCapError, match="not sent"):
        a.complete([{"role": "user", "content": "hi"}], max_tokens=600)
    assert t.calls == []
    assert a.spent_usd == 0


def test_cap_stops_later_calls_after_spend_accumulates():
    t = FakeTransport(prompt=1000, completion=1000)  # $0.012 per call
    a = OpenAIAdapter("m", 0.03, prices=PRICES_T, transport=t, api_key="k")
    a.complete([{"role": "user", "content": "hi"}], max_tokens=1000)
    a.complete([{"role": "user", "content": "hi"}], max_tokens=1000)
    with pytest.raises(CostCapError):
        a.complete([{"role": "user", "content": "hi"}], max_tokens=1000)
    assert len(t.calls) == 2


def test_bad_response_shape():
    a = OpenAIAdapter("m", 1.0, prices=PRICES_T, transport=lambda *args: {"oops": 1}, api_key="k")
    with pytest.raises(LiveCallError, match="unexpected"):
        a.complete([{"role": "user", "content": "hi"}])


def test_budget_stop_flag():
    assert CostCapError.is_budget_stop is True
