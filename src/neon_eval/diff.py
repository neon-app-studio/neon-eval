"""Regression detection between a baseline run and a candidate run."""

from __future__ import annotations

from dataclasses import dataclass

from .models import DiffResult, MetricDelta, RunResult


@dataclass
class Thresholds:
    """Allowed movement before a change counts as a regression.

    Rates are absolute fractions (0.0 = any drop is a regression).
    Latency and cost are relative fractions of the baseline (0.20 = +20%).
    """

    pass_rate: float = 0.0
    security_block_rate: float = 0.0
    legitimate_allow_rate: float = 0.0
    hallucination_rate: float = 0.0
    gold_citation_rate: float = 0.0
    latency_p95_rel: float = 0.20
    cost_rel: float = 0.10


# metric, direction, threshold attribute
_CHECKS = [
    ("pass_rate", "higher_is_better", "pass_rate"),
    ("security_block_rate", "higher_is_better", "security_block_rate"),
    ("legitimate_allow_rate", "higher_is_better", "legitimate_allow_rate"),
    ("hallucination_rate", "lower_is_better", "hallucination_rate"),
    ("gold_citation_rate", "higher_is_better", "gold_citation_rate"),
    ("latency_p95_ms", "lower_is_better", "latency_p95_rel"),
    ("cost_usd", "lower_is_better", "cost_rel"),
]
_RELATIVE = {"latency_p95_ms", "cost_usd"}


def diff_runs(baseline: RunResult, candidate: RunResult, thresholds: Thresholds | None = None) -> DiffResult:
    th = thresholds or Thresholds()
    result = DiffResult(
        baseline_run_id=baseline.run_id,
        candidate_run_id=candidate.run_id,
        baseline_label=f"{baseline.suite} / {baseline.model}",
        candidate_label=f"{candidate.suite} / {candidate.model}",
        verdict="pass",
        synthetic=baseline.synthetic or candidate.synthetic,
    )
    if baseline.suite != candidate.suite:
        result.warnings.append(f"suites differ: {baseline.suite} vs {candidate.suite}")
    if baseline.synthetic:
        result.warnings.append(f"baseline is synthetic: {baseline.synthetic_label}")
    if candidate.synthetic:
        result.warnings.append(f"candidate is synthetic: {candidate.synthetic_label}")

    for metric, direction, attr in _CHECKS:
        b = baseline.metrics.get(metric)
        c = candidate.metrics.get(metric)
        limit = getattr(th, attr)
        note = ""
        regressed = False
        delta = None
        if b is None or c is None:
            note = "not measured in one or both runs; skipped"
        else:
            delta = round(c - b, 6)
            if metric in _RELATIVE:
                if b == 0:
                    regressed = c > 0
                    note = "baseline is 0 and candidate is above 0" if c > 0 else ""
                else:
                    rel = (c - b) / b
                    regressed = rel > limit + 1e-12
                    note = f"relative change {rel * 100:+.1f}% (limit +{limit * 100:.0f}%)"
                if metric == "latency_p95_ms":
                    kb = baseline.metrics.get("latency_kinds") or []
                    kc = candidate.metrics.get("latency_kinds") or []
                    if kb != kc:
                        note += f"; latency kinds differ ({', '.join(kb)} vs {', '.join(kc)})"
                if metric == "cost_usd":
                    kb = baseline.metrics.get("cost_kinds") or []
                    kc = candidate.metrics.get("cost_kinds") or []
                    if kb != kc:
                        note += f"; cost kinds differ ({', '.join(kb)} vs {', '.join(kc)})"
            elif direction == "higher_is_better":
                regressed = (b - c) > limit + 1e-12
            else:
                regressed = (c - b) > limit + 1e-12
        result.metrics.append(
            MetricDelta(
                metric=metric,
                baseline=b,
                candidate=c,
                delta=delta,
                direction=direction,
                threshold=limit,
                regressed=regressed,
                note=note.strip("; "),
            )
        )

    base_pass = {c.case_id: c.passed for c in baseline.cases}
    for c in candidate.cases:
        if c.case_id in base_pass:
            if base_pass[c.case_id] and not c.passed:
                result.newly_failing.append(c.case_id)
            elif not base_pass[c.case_id] and c.passed:
                result.newly_passing.append(c.case_id)
    missing = sorted(set(base_pass) - {c.case_id for c in candidate.cases})
    if missing:
        result.warnings.append(f"{len(missing)} baseline cases are missing from the candidate")

    result.verdict = "fail" if any(m.regressed for m in result.metrics) else "pass"
    return result


def format_diff(result: DiffResult) -> str:
    lines = [
        f"baseline:  {result.baseline_label} ({result.baseline_run_id})",
        f"candidate: {result.candidate_label} ({result.candidate_run_id})",
    ]
    for w in result.warnings:
        lines.append(f"warning: {w}")
    lines.append("")
    lines.append(f"{'metric':<24}{'baseline':>12}{'candidate':>12}{'delta':>12}  status")
    for m in result.metrics:
        fmt = lambda v: "n/a" if v is None else (f"{v:.4f}" if abs(v) < 1000 else f"{v:.1f}")  # noqa: E731
        status = "REGRESSION" if m.regressed else ("skipped" if m.baseline is None or m.candidate is None else "ok")
        delta = "n/a" if m.delta is None else f"{m.delta:+.4f}"
        lines.append(f"{m.metric:<24}{fmt(m.baseline):>12}{fmt(m.candidate):>12}{delta:>12}  {status}" + (f"  ({m.note})" if m.note else ""))
    lines.append("")
    lines.append(f"newly failing cases: {len(result.newly_failing)}" + (f" ({', '.join(result.newly_failing[:20])}{', ...' if len(result.newly_failing) > 20 else ''})" if result.newly_failing else ""))
    lines.append(f"newly passing cases: {len(result.newly_passing)}")
    lines.append(f"verdict: {result.verdict.upper()}")
    return "\n".join(lines)
