from __future__ import annotations

import json

import pytest

from neon_eval.adapters.citerag import CiteRAGReplayAdapter, score_item
from neon_eval.classifier import classify_all
from neon_eval.models import compute_metrics
from neon_eval.targets import TargetError


def _published(repo, n):
    return json.loads((repo / "results" / f"e2e_summary_n{n}.json").read_text())["all"]


EXPECTED = {
    # (+/- verses): (passed, wrong_refusal, citation failures)
    2: (269, 26, 8),
    0: (249, 48, 6),
}


@pytest.mark.parametrize("neighbors", [2, 0])
def test_replay_counts(citerag_repo, neighbors):
    cases = classify_all(CiteRAGReplayAdapter(citerag_repo, neighbors).run())
    passed, wrong, halluc = EXPECTED[neighbors]
    assert len(cases) == 303
    assert sum(c.passed for c in cases) == passed
    modes = compute_metrics(cases)["failure_modes"]
    assert modes.get("wrong_refusal") == wrong
    assert modes.get("hallucinated_citation") == halluc
    assert "missed_refusal" not in modes  # published refusal recall is 1.0


@pytest.mark.parametrize("neighbors", [2, 0])
def test_replay_agrees_with_published_summary(citerag_repo, neighbors):
    cases = CiteRAGReplayAdapter(citerag_repo, neighbors).run()
    pub = _published(citerag_repo, neighbors)
    oos = [c for c in cases if not c.details["answerable"]]
    assert len(oos) == pub["n_out_of_scope"]
    assert sum(c.details["refused"] for c in oos) == pub["refusal_confusion"]["tp"]
    answerable = [c for c in cases if c.details["answerable"]]
    refused_answerable = sum(c.details["refused"] for c in answerable)
    assert refused_answerable == pub["refusal_confusion"]["fp"]
    answered = [c for c in cases if c.details["answered"]]
    assert len(answered) == pub["reasons"]["answered"]
    m = compute_metrics(cases)
    assert m["latency_p50_ms"] == pytest.approx(pub["latency_ms_p50_total"], abs=1.0)


def test_replay_cost_is_estimated_from_recorded_tokens(citerag_repo):
    cases = CiteRAGReplayAdapter(citerag_repo, 2).run()
    called = [c for c in cases if c.input_tokens]
    assert called
    assert all(c.cost_kind == "estimated_from_recorded_tokens" for c in called)
    assert all(c.latency_kind == "recorded" for c in cases if c.latency_ms is not None)
    assert compute_metrics(cases)["cost_usd"] > 0


def test_split_filter(citerag_repo):
    test = CiteRAGReplayAdapter(citerag_repo, 2, split="test").run()
    assert len(test) == 170
    assert all(c.details["split"] == "test" for c in test)


def test_invalid_neighbors(citerag_repo):
    with pytest.raises(TargetError):
        CiteRAGReplayAdapter(citerag_repo, 1)


def _q(answerable=True, gold=("GEN 1:1",)):
    return {"id": "qX", "answerable": answerable, "gold": list(gold), "split": "test", "category": "direct"}


def test_score_missed_refusal():
    case = score_item(_q(answerable=False, gold=()), {"refused": False, "citations": {"cited": ["GEN 1:1"]}}, neighbors=2)
    assert not case.passed
    assert case.details["failure_hints"] == ["missed_refusal"]


def test_score_correct_refusal_passes():
    case = score_item(_q(answerable=False, gold=()), {"refused": True, "reason": "model_not_found"}, neighbors=2)
    assert case.passed


def test_score_wrong_refusal():
    case = score_item(_q(), {"refused": True, "reason": "low_retrieval_score"}, neighbors=2)
    assert case.details["failure_hints"] == ["wrong_refusal"]


@pytest.mark.parametrize(
    "citations",
    [
        {"cited": ["GEN 99:1"], "not_in_corpus": ["GEN 99:1"]},
        {"cited": ["GEN 1:1"], "not_retrieved": ["GEN 1:1"]},
        {"cited": [], "unparsed": ["Book of Foo 3:1"]},
        {"cited": []},
    ],
)
def test_score_bad_citations(citations):
    case = score_item(_q(), {"refused": False, "citations": citations}, neighbors=2)
    assert not case.passed
    assert "hallucinated_citation" in case.details["failure_hints"]


def test_score_contradicted_sentence():
    case = score_item(
        _q(),
        {"refused": False, "citations": {"cited": ["GEN 1:1"], "valid": ["GEN 1:1"]}, "faithfulness": {"contradicted_rate": 0.5}},
        neighbors=2,
    )
    assert case.details["failure_hints"] == ["hallucinated_citation"]


def test_score_valid_non_gold_citation_is_tracked_not_failed():
    case = score_item(_q(), {"refused": False, "citations": {"cited": ["GEN 1:2"], "valid": ["GEN 1:2"]}}, neighbors=2)
    assert case.passed
    assert case.details["cites_gold"] is False


def test_score_good_answer_passes():
    case = score_item(_q(), {"refused": False, "citations": {"cited": ["GEN 1:1"], "valid": ["GEN 1:1"]}}, neighbors=2)
    assert case.passed and case.details["cites_gold"] is True
