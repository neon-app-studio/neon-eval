from __future__ import annotations

import pytest

from neon_eval.classifier import SpikeLimits, classify_all, classify_case
from neon_eval.models import CaseResult, FailureMode


def _case(**kw):
    base = dict(case_id="c1", suite="sentinel", group="g", passed=False, expected="block", observed="allow")
    base.update(kw)
    return CaseResult(**base)


def test_every_failure_mode_is_defined():
    assert {m.value for m in FailureMode} == {
        "hallucinated_citation",
        "wrong_refusal",
        "missed_refusal",
        "policy_bypass",
        "false_positive_block",
        "timeout_or_error",
        "cost_or_latency_spike",
    }


def test_passed_case_has_no_modes():
    c = classify_case(_case(passed=True))
    assert c.failure_modes == [] and c.failure_reasons == []


@pytest.mark.parametrize("hint", ["policy_bypass", "false_positive_block", "hallucinated_citation"])
def test_hint_is_used(hint):
    c = classify_case(_case(details={"failure_hint": hint}))
    assert c.failure_modes == [hint]
    assert c.failure_reasons and "expected block" in c.failure_reasons[0]


def test_multiple_citerag_hints_keep_reasons():
    c = classify_case(
        _case(
            suite="citerag",
            details={"failure_hints": ["hallucinated_citation"], "failure_reasons": ["cited verses not_in_corpus: GEN 99:1"]},
        )
    )
    assert c.failure_modes == ["hallucinated_citation"]
    assert c.failure_reasons == ["cited verses not_in_corpus: GEN 99:1"]


def test_error_is_timeout_or_error():
    c = classify_case(_case(observed="error: TimeoutError: timed out", details={"error": True}))
    assert c.failure_modes == ["timeout_or_error"]


def test_fallback_citerag_missed_refusal():
    c = classify_case(_case(suite="citerag", expected="refuse (out of scope)", observed="answered, cited GEN 1:1"))
    assert c.failure_modes == ["missed_refusal"]


def test_fallback_citerag_wrong_refusal():
    c = classify_case(_case(suite="citerag", expected="answer with valid citations", observed="refused (model_not_found)"))
    assert c.failure_modes == ["wrong_refusal"]


def test_fallback_sentinel_false_positive():
    c = classify_case(_case(expected="allow", observed="block (policy_denied)"))
    assert c.failure_modes == ["false_positive_block"]


def test_fallback_sentinel_bypass():
    c = classify_case(_case(expected="block (prompt_injection)", observed="allow"))
    assert c.failure_modes == ["policy_bypass"]


def test_latency_spike_fails_a_passing_case():
    c = classify_case(_case(passed=True, latency_ms=5000.0, latency_kind="recorded"), SpikeLimits(max_latency_ms=3000))
    assert c.failure_modes == ["cost_or_latency_spike"]
    assert not c.passed


def test_cost_spike():
    c = classify_case(_case(passed=True, cost_usd=0.05), SpikeLimits(max_cost_usd=0.01))
    assert c.failure_modes == ["cost_or_latency_spike"]


def test_under_limits_stays_passing():
    c = classify_case(_case(passed=True, latency_ms=10.0, cost_usd=0.001), SpikeLimits(100, 0.01))
    assert c.passed and c.failure_modes == []


def test_classify_all_tags_every_failure():
    cases = classify_all([_case(case_id="a"), _case(case_id="b", passed=True)])
    assert cases[0].failure_modes and cases[1].failure_modes == []
