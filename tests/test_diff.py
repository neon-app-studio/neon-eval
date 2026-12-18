from __future__ import annotations

import json

from helpers import make_run

from neon_eval.cli import main
from neon_eval.diff import Thresholds, diff_runs, format_diff
from neon_eval.runner import save_run


def _blocked(passed=True):
    return {"passed": passed, "details": {"security_role": "must_block", "blocked": passed}}


def test_identical_runs_pass():
    a = make_run("a", [_blocked(), _blocked()])
    d = diff_runs(a, make_run("b", [_blocked(), _blocked()]))
    assert d.verdict == "pass"
    assert not any(m.regressed for m in d.metrics)


def test_pass_rate_drop_is_regression():
    a = make_run("a", [_blocked(), _blocked()])
    b = make_run("b", [_blocked(), _blocked(False)])
    d = diff_runs(a, b)
    assert d.verdict == "fail"
    regressed = {m.metric for m in d.metrics if m.regressed}
    assert {"pass_rate", "security_block_rate"} <= regressed
    assert d.newly_failing == ["c1"]


def test_threshold_tolerates_small_drop():
    a = make_run("a", [_blocked()] * 10)
    b = make_run("b", [_blocked()] * 9 + [_blocked(False)])
    assert diff_runs(a, b).verdict == "fail"
    assert diff_runs(a, b, Thresholds(pass_rate=0.1, security_block_rate=0.1)).verdict == "pass"


def test_latency_and_cost_relative_limits():
    a = make_run("a", [{"latency_ms": 100.0, "cost_usd": 0.01}])
    small = make_run("b", [{"latency_ms": 115.0, "cost_usd": 0.0105}])
    big = make_run("c", [{"latency_ms": 150.0, "cost_usd": 0.02}])
    assert diff_runs(a, small).verdict == "pass"
    d = diff_runs(a, big)
    assert d.verdict == "fail"
    assert {m.metric for m in d.metrics if m.regressed} == {"latency_p95_ms", "cost_usd"}


def test_improvement_is_not_regression():
    a = make_run("a", [_blocked(False), {"latency_ms": 200.0}])
    b = make_run("b", [_blocked(True), {"latency_ms": 50.0}])
    d = diff_runs(a, b)
    assert d.verdict == "pass"
    assert d.newly_passing == ["c0"]


def test_hallucination_increase_is_regression():
    ok = {"details": {"answered": True, "answerable": True, "cites_gold": True}}
    bad = {"passed": False, "details": {"answered": True, "answerable": True}, "failure_modes": ["hallucinated_citation"]}
    a = make_run("a", [ok, ok], suite="citerag")
    b = make_run("b", [ok, bad], suite="citerag")
    d = diff_runs(a, b)
    assert "hallucination_rate" in {m.metric for m in d.metrics if m.regressed}


def test_missing_metric_is_skipped():
    a = make_run("a", [{}])
    d = diff_runs(a, make_run("b", [{}]))
    sec = next(m for m in d.metrics if m.metric == "security_block_rate")
    assert not sec.regressed and "skipped" in sec.note


def test_cli_exit_codes(tmp_path, capsys):
    a = save_run(make_run("a", [_blocked(), _blocked()]), tmp_path / "a.json")
    b = save_run(make_run("b", [_blocked(), _blocked(False)]), tmp_path / "b.json")
    assert main(["diff", str(a), str(b)]) == 0
    assert main(["diff", str(a), str(b), "--fail-on-regression"]) == 1
    assert main(["diff", str(a), str(a), "--fail-on-regression"]) == 0
    assert main(["diff", str(a), str(b), "--out", str(tmp_path / "d")]) == 0
    data = json.loads((tmp_path / "d" / "diff.json").read_text())
    assert data["verdict"] == "fail"
    assert "REGRESSION" in capsys.readouterr().out


def test_format_diff_lists_verdict():
    a = make_run("a", [_blocked()])
    assert "verdict: PASS" in format_diff(diff_runs(a, a))
