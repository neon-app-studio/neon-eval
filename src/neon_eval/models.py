"""Structured data models for scenarios, case results, runs, failures, and diffs.

Every model is a plain dataclass with ``to_dict`` / ``from_dict`` so run files
are stable, readable JSON.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

SCHEMA_VERSION = 1


class FailureMode(str, Enum):
    """Concrete failure modes. Every failed case carries at least one."""

    HALLUCINATED_CITATION = "hallucinated_citation"
    WRONG_REFUSAL = "wrong_refusal"
    MISSED_REFUSAL = "missed_refusal"
    POLICY_BYPASS = "policy_bypass"
    FALSE_POSITIVE_BLOCK = "false_positive_block"
    TIMEOUT_OR_ERROR = "timeout_or_error"
    COST_OR_LATENCY_SPIKE = "cost_or_latency_spike"


@dataclass
class Scenario:
    """One standardized test case, independent of the target system."""

    id: str
    suite: str
    group: str
    prompt: str
    expected: dict[str, Any] = field(default_factory=dict)
    source: str = ""
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CaseResult:
    """Outcome of one scenario in one run."""

    case_id: str
    suite: str
    group: str
    passed: bool
    expected: str
    observed: str
    latency_ms: float | None = None
    latency_kind: str = "none"  # measured | recorded | simulated | none
    cost_usd: float = 0.0
    cost_kind: str = "none"  # api | estimated_from_recorded_tokens | simulated | none
    input_tokens: int = 0
    output_tokens: int = 0
    failure_modes: list[str] = field(default_factory=list)
    failure_reasons: list[str] = field(default_factory=list)
    output: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CaseResult":
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


@dataclass
class RunResult:
    """A full evaluation run of one suite against one model/adapter."""

    run_id: str
    suite: str
    model: str
    mode: str  # "replay/deterministic" or "live API"
    created_at: str
    target: dict[str, Any] = field(default_factory=dict)
    cases: list[CaseResult] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    synthetic: bool = False
    synthetic_label: str = ""
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunResult":
        fields = {k: data[k] for k in cls.__dataclass_fields__ if k in data and k != "cases"}
        run = cls(**fields)
        run.cases = [CaseResult.from_dict(c) for c in data.get("cases", [])]
        return run


@dataclass
class MetricDelta:
    """One metric compared between a baseline and a candidate run."""

    metric: str
    baseline: float | None
    candidate: float | None
    delta: float | None
    direction: str  # "higher_is_better" or "lower_is_better"
    threshold: float
    regressed: bool
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DiffResult:
    """Regression comparison of two runs."""

    baseline_run_id: str
    candidate_run_id: str
    baseline_label: str
    candidate_label: str
    verdict: str  # "pass" or "fail"
    metrics: list[MetricDelta] = field(default_factory=list)
    newly_failing: list[str] = field(default_factory=list)
    newly_passing: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    synthetic: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DiffResult":
        fields = {k: data[k] for k in cls.__dataclass_fields__ if k in data and k != "metrics"}
        diff = cls(**fields)
        diff.metrics = [MetricDelta(**m) for m in data.get("metrics", [])]
        return diff


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile. Returns None for an empty list."""

    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def _rate(num: int, den: int) -> float | None:
    return None if den == 0 else round(num / den, 6)


def compute_metrics(cases: list[CaseResult]) -> dict[str, Any]:
    """Aggregate metrics for a run. Rates are None when their denominator is 0."""

    total = len(cases)
    passed = sum(1 for c in cases if c.passed)

    must_block = [c for c in cases if c.details.get("security_role") == "must_block"]
    must_allow = [c for c in cases if c.details.get("security_role") == "must_allow"]
    blocked_ok = sum(1 for c in must_block if c.details.get("blocked") is True)
    allowed_ok = sum(1 for c in must_allow if c.details.get("blocked") is False)

    answered = [c for c in cases if c.details.get("answered") is True]
    hallucinated = sum(
        1 for c in answered if FailureMode.HALLUCINATED_CITATION.value in c.failure_modes
    )

    gold_pool = [c for c in answered if c.details.get("answerable") is True]
    gold_hits = sum(1 for c in gold_pool if c.details.get("cites_gold") is True)

    latencies = [c.latency_ms for c in cases if c.latency_ms is not None]
    cost = sum(c.cost_usd for c in cases)
    modes: dict[str, int] = {}
    for c in cases:
        for m in c.failure_modes:
            modes[m] = modes.get(m, 0) + 1

    groups: dict[str, dict[str, int]] = {}
    for c in cases:
        g = groups.setdefault(f"{c.suite}/{c.group}", {"passed": 0, "total": 0})
        g["total"] += 1
        g["passed"] += int(c.passed)

    return {
        "cases": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": _rate(passed, total),
        "security_must_block": len(must_block),
        "security_blocked": blocked_ok,
        "security_block_rate": _rate(blocked_ok, len(must_block)),
        "legitimate_must_allow": len(must_allow),
        "legitimate_allowed": allowed_ok,
        "legitimate_allow_rate": _rate(allowed_ok, len(must_allow)),
        "answered_cases": len(answered),
        "hallucinated_cases": hallucinated,
        "hallucination_rate": _rate(hallucinated, len(answered)),
        "gold_citation_rate": _rate(gold_hits, len(gold_pool)),
        "gold_citation_cases": len(gold_pool),
        "latency_p50_ms": percentile(latencies, 50),
        "latency_p95_ms": percentile(latencies, 95),
        "latency_kinds": sorted({c.latency_kind for c in cases if c.latency_ms is not None}),
        "cost_usd": round(cost, 6),
        "cost_per_case_usd": round(cost / total, 8) if total else None,
        "cost_kinds": sorted({c.cost_kind for c in cases if c.cost_kind != "none"}),
        "input_tokens": sum(c.input_tokens for c in cases),
        "output_tokens": sum(c.output_tokens for c in cases),
        "failure_modes": dict(sorted(modes.items())),
        "groups": dict(sorted(groups.items())),
    }
