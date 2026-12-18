"""Live model callers for OpenAI and xAI, with a hard dollar cap.

Both providers expose an OpenAI-compatible ``/chat/completions`` endpoint, so
one implementation does the HTTP work with the standard library only.

Safety rules:

* A caller cannot be built without a positive ``max_cost_usd`` cap.
* Before each request, the worst-case cost of that request (prompt tokens plus
  the output-token limit, at list price) is added to what has been spent. If
  that would pass the cap, the request is never sent.
* A model with no price in the table is refused, because its cost cannot be
  bounded.
* Keys are read from ``OPENAI_API_KEY`` / ``XAI_API_KEY`` and never logged.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

Transport = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]


@dataclass(frozen=True)
class Price:
    input_per_m: float
    output_per_m: float
    source: str


# USD per 1M tokens. Only verified list prices are listed.
PRICES: dict[str, Price] = {
    # OpenAI API docs (developers.openai.com/api/docs/models/gpt-4o-mini, verified Dec 18, 2026)
    "gpt-4o-mini": Price(0.15, 0.60, "OpenAI API docs (gpt-4o-mini)"),
    # OpenAI API docs (developers.openai.com/api/docs/models/gpt-4.1-mini, verified Dec 18, 2026)
    "gpt-4.1-mini": Price(0.40, 1.60, "OpenAI API docs (gpt-4.1-mini)"),
    # neon-app-studio/citerag src/citerag/config.py (checked Dec 11, 2026)
    "gpt-6.2-sol": Price(2.00, 10.00, "citerag config.py"),
    # neon-app-studio/neon-sentinel prices/grok.json (micro-dollars converted)
    "grok-4.7": Price(2.00, 6.00, "neon-sentinel prices/grok.json"),
}


class CostCapError(RuntimeError):
    """The next request could pass the dollar cap, so it was not sent."""

    is_budget_stop = True


class LiveCallError(RuntimeError):
    """A live call failed or was refused before sending."""


def urllib_transport(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8")
    req_headers = {"User-Agent": "neon-eval/0.1", **headers}
    request = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - https only
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise LiveCallError(f"HTTP {exc.code} from model API") from None
    except urllib.error.URLError as exc:
        raise LiveCallError(f"model API unreachable: {exc.reason}") from None


class ChatAdapter:
    provider = "chat"
    base_url = ""
    key_env = ""

    def __init__(
        self,
        model: str,
        max_cost_usd: float | None,
        *,
        prices: dict[str, Price] | None = None,
        transport: Transport | None = None,
        timeout_s: float = 60.0,
        api_key: str | None = None,
    ) -> None:
        if max_cost_usd is None or max_cost_usd <= 0:
            raise LiveCallError("a positive max_cost_usd dollar cap is required for live calls")
        table = PRICES if prices is None else prices
        if model not in table:
            raise LiveCallError(f"no price for model {model!r}; refusing because cost cannot be bounded")
        self.model = model
        self.price = table[model]
        self.max_cost_usd = float(max_cost_usd)
        self.transport = transport or urllib_transport
        self.timeout_s = timeout_s
        self._api_key = api_key
        self.spent_usd = 0.0
        self.calls = 0
        self.last_usage: dict[str, Any] | None = None

    @property
    def spec(self) -> str:
        return f"{self.provider}:{self.model}"

    def estimate_usd(self, input_tokens: int, output_tokens: int) -> float:
        return input_tokens / 1e6 * self.price.input_per_m + output_tokens / 1e6 * self.price.output_per_m

    @staticmethod
    def _approx_tokens(messages: list[dict[str, str]]) -> int:
        # Conservative: 1 token per 3 characters plus chat framing.
        chars = sum(len(m.get("content", "")) for m in messages)
        return chars // 3 + 8 * len(messages) + 8

    def complete(self, messages: list[dict[str, str]], max_tokens: int = 600) -> tuple[str, dict[str, Any]]:
        worst = self.estimate_usd(self._approx_tokens(messages), max_tokens)
        if self.spent_usd + worst > self.max_cost_usd:
            raise CostCapError(
                f"cost cap ${self.max_cost_usd:.4f} would be exceeded "
                f"(spent ${self.spent_usd:.6f}, next request worst case ${worst:.6f}); request not sent"
            )
        key = self._api_key if self._api_key is not None else os.environ.get(self.key_env, "").strip()
        if not key:
            raise LiveCallError(f"{self.key_env} is not set")
        body = {"model": self.model, "messages": messages, "max_tokens": max_tokens, "temperature": 0}
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        t0 = time.perf_counter()
        data = self.transport(self.base_url.rstrip("/") + "/chat/completions", headers, body, self.timeout_s)
        latency = time.perf_counter() - t0
        try:
            text = (data["choices"][0]["message"].get("content") or "").strip()
        except (KeyError, IndexError, TypeError, AttributeError):
            raise LiveCallError("model API returned an unexpected response shape") from None
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
        completion_tokens = int(usage.get("completion_tokens", 0) or 0)
        cost = self.estimate_usd(prompt_tokens, completion_tokens)
        self.spent_usd += cost
        self.calls += 1
        self.last_usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost_usd": cost,
            "latency_s": latency,
        }
        if self.spent_usd > self.max_cost_usd:
            raise CostCapError(
                f"cost cap ${self.max_cost_usd:.4f} exceeded after the call (spent ${self.spent_usd:.6f})"
            )
        return text, dict(self.last_usage)


class OpenAIAdapter(ChatAdapter):
    provider = "openai"
    base_url = "https://api.openai.com/v1"
    key_env = "OPENAI_API_KEY"


class XAIAdapter(ChatAdapter):
    provider = "xai"
    base_url = "https://api.x.ai/v1"
    key_env = "XAI_API_KEY"


LIVE_PROVIDERS: dict[str, type[ChatAdapter]] = {
    "openai": OpenAIAdapter,
    "xai": XAIAdapter,
}


def is_live_model(spec: str) -> bool:
    """True when a model spec targets a live provider (provider:model)."""

    if ":" not in spec:
        return False
    provider, _, model = spec.partition(":")
    return provider in LIVE_PROVIDERS and bool(model.strip())


def build_live_caller(
    spec: str,
    max_cost_usd: float | None,
    *,
    prices: dict[str, Price] | None = None,
    transport: Transport | None = None,
    timeout_s: float = 60.0,
    api_key: str | None = None,
) -> ChatAdapter:
    """Build a dollar-capped live model caller from provider:model."""

    if ":" not in spec:
        raise LiveCallError(f"live model spec must be 'provider:model' (got {spec!r})")
    provider, _, model = spec.partition(":")
    cls = LIVE_PROVIDERS.get(provider)
    if cls is None or not model.strip():
        raise LiveCallError(f"unknown live provider {provider!r}; supported: {', '.join(sorted(LIVE_PROVIDERS))}")
    return cls(
        model.strip(),
        max_cost_usd,
        prices=prices,
        transport=transport,
        timeout_s=timeout_s,
        api_key=api_key,
    )
