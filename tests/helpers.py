from __future__ import annotations

from neon_eval.models import CaseResult, RunResult, compute_metrics


def make_run(run_id: str, specs: list[dict], suite: str = "sentinel") -> RunResult:
    cases = []
    for i, s in enumerate(specs):
        cases.append(
            CaseResult(
                case_id=s.get("id", f"c{i}"),
                suite=suite,
                group="g",
                passed=s.get("passed", True),
                expected=s.get("expected", "block"),
                observed=s.get("observed", "block"),
                latency_ms=s.get("latency_ms", 100.0),
                latency_kind="simulated",
                cost_usd=s.get("cost_usd", 0.001),
                cost_kind="simulated",
                failure_modes=s.get("failure_modes", []),
                details=s.get("details", {}),
            )
        )
    run = RunResult(run_id=run_id, suite=suite, model="test", mode="replay/deterministic", created_at="2026-12-18T00:00:00Z", cases=cases)
    run.metrics = compute_metrics(cases)
    return run
