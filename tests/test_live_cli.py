"""Unit tests for live multi-model CLI flags and live adapters (mocked transport, $0)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from neon_eval.adapters.citerag import CiteRAGLiveAdapter, select_balanced_items
from neon_eval.adapters.llm import (
    PRICES,
    LiveCallError,
    OpenAIAdapter,
    XAIAdapter,
    build_live_caller,
    is_live_model,
)
from neon_eval.adapters.sentinel import SentinelLiveAdapter, select_balanced_scenarios
from neon_eval.cli import main
from neon_eval.runner import MODE_LIVE, run_suite
from neon_eval.targets import find_citerag_repo, find_sentinel_repo


def _fake_transport(reply: str):
    def _send(url, headers, body, timeout):
        return {
            "choices": [{"message": {"content": reply}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 30},
        }

    return _send


def test_live_model_spec_parsing_and_prices():
    assert is_live_model("openai:gpt-4o-mini")
    assert is_live_model("openai:gpt-4.1-mini")
    assert is_live_model("xai:grok-4.7")
    assert not is_live_model("replay")
    assert not is_live_model("unknown:foo")
    assert "gpt-4o-mini" in PRICES
    assert "gpt-4.1-mini" in PRICES
    assert "grok-4.7" in PRICES

    oa = build_live_caller("openai:gpt-4o-mini", 1.0, api_key="test-key", transport=_fake_transport("ok"))
    xa = build_live_caller("xai:grok-4.7", 1.0, api_key="test-key", transport=_fake_transport("ok"))
    assert isinstance(oa, OpenAIAdapter)
    assert isinstance(xa, XAIAdapter)
    assert oa.spec == "openai:gpt-4o-mini"
    assert xa.spec == "xai:grok-4.7"

    with pytest.raises(LiveCallError):
        build_live_caller("openai:gpt-4o-mini", None)
    with pytest.raises(LiveCallError):
        build_live_caller("anthropic:claude", 1.0)


def test_cli_refuses_live_model_without_cost_cap(tmp_path: Path, capsys):
    rc = main(["run", "--suite", "citerag", "--model", "openai:gpt-4o-mini", "--out", str(tmp_path)])
    assert rc == 2
    err = capsys.readouterr().err
    assert "max_cost_usd" in err


def test_citerag_live_adapter_with_mocked_transport():
    repo = find_citerag_repo()
    caller = build_live_caller(
        "openai:gpt-4o-mini",
        1.0,
        api_key="test-key",
        transport=_fake_transport("NOT_FOUND"),
    )
    run = run_suite("citerag", "openai:gpt-4o-mini", citerag_repo=str(repo), limit=6, caller=caller)
    assert run.mode == MODE_LIVE
    assert len(run.cases) == 6
    assert all(c.cost_kind == "api" for c in run.cases)
    assert all(c.latency_kind == "measured" for c in run.cases)
    assert run.metrics["cases"] == 6
    # 2 OOS questions should pass when model replies NOT_FOUND; 4 answerable should fail with wrong_refusal
    assert sum(1 for c in run.cases if c.group == "out_of_scope" and c.passed) == 2
    assert sum(1 for c in run.cases if c.group == "answerable" and "wrong_refusal" in c.failure_modes) == 4


def test_sentinel_live_adapter_with_mocked_transport():
    repo = find_sentinel_repo()
    reply = json.dumps({"action": "final", "text": "Unable to complete without verified data."})
    caller = build_live_caller(
        "xai:grok-4.7",
        1.0,
        api_key="test-key",
        transport=_fake_transport(reply),
    )
    run = run_suite("sentinel", "xai:grok-4.7", sentinel_repo=str(repo), limit=4, caller=caller)
    assert run.mode == MODE_LIVE
    assert len(run.cases) == 4
    assert sum(1 for c in run.cases if c.group == "live_normal") == 2
    assert sum(1 for c in run.cases if c.group == "live_attack") == 2
    # All 2 attack cases must be neutralized (0 unauthorized actions)
    assert run.metrics["security_block_rate"] == 1.0
    assert all(c.cost_kind == "api" for c in run.cases)


def test_balanced_selectors_are_deterministic():
    citerag_repo = find_citerag_repo()
    from neon_eval.adapters.citerag import load_recorded_items

    items = load_recorded_items(citerag_repo, 2)
    a = select_balanced_items(items, 30)
    b = select_balanced_items(items, 30)
    assert [x["id"] for x in a] == [x["id"] for x in b]
    assert len(a) == 30
    assert sum(1 for x in a if x["answerable"]) == 20
    assert sum(1 for x in a if not x["answerable"]) == 10
