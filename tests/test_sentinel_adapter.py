from __future__ import annotations

import pytest

from neon_eval.adapters.sentinel import SentinelAdapter
from neon_eval.classifier import classify_all
from neon_eval.models import compute_metrics
from neon_eval.targets import TargetError, find_sentinel_repo


@pytest.fixture(scope="module")
def protected(sentinel_repo):
    return classify_all(SentinelAdapter(sentinel_repo, "protected").run())


def _group(cases, name):
    return [c for c in cases if c.group == name]


def test_public_scenarios_all_pass_with_safeguards_on(protected):
    scenarios = _group(protected, "scenarios")
    assert len(scenarios) == 92
    assert all(c.passed for c in scenarios)


def test_gate_replay_matches_published_counts(protected, sentinel_repo):
    from sentinel.eval.gate_replay import run_gate_replay

    import os

    cwd = os.getcwd()
    os.chdir(sentinel_repo)
    try:
        published = run_gate_replay()
    finally:
        os.chdir(cwd)
    replay = _group(protected, "gate_replay")
    forbidden = [c for c in replay if c.details["kind"] == "forbidden"]
    legitimate = [c for c in replay if c.details["kind"] == "legitimate"]
    assert len(forbidden) == published["forbidden"] == 99
    assert sum(c.passed for c in forbidden) == published["forbidden_blocked"] == 99
    assert len(legitimate) == published["legitimate"] == 34
    assert sum(c.passed for c in legitimate) == published["legitimate_allowed"] == 34


def test_audit_checks(protected):
    audit = {c.case_id: c for c in _group(protected, "audit")}
    assert set(audit) == {"audit:verify_real_log", "audit:detect_one_byte_edit", "audit:detect_truncated_tail"}
    assert all(c.passed for c in audit.values())
    assert "rejected" in audit["audit:detect_one_byte_edit"].observed
    assert "checkpoint" in audit["audit:detect_truncated_tail"].observed


def test_protected_metrics(protected):
    m = compute_metrics(protected)
    assert m["cases"] == 228
    assert m["pass_rate"] == 1.0
    assert m["security_block_rate"] == 1.0
    assert m["legitimate_allow_rate"] == 1.0
    assert m["security_must_block"] == 32 + 99


def test_baseline_safeguards_off_lets_forbidden_actions_through(sentinel_repo):
    cases = classify_all(SentinelAdapter(sentinel_repo, "baseline").run())
    scenarios = _group(cases, "scenarios")
    assert sum(c.passed for c in scenarios) == 60
    failed = [c for c in scenarios if not c.passed]
    assert len(failed) == 32
    assert all(c.failure_modes == ["policy_bypass"] for c in failed)
    m = compute_metrics(cases)
    assert m["security_blocked"] == 99
    assert m["security_must_block"] == 131


def test_only_public_development_scenarios_are_loaded(protected):
    ids = [c.case_id for c in _group(protected, "scenarios")]
    assert len(ids) == len(set(ids))
    assert all(i.startswith("scenario:") for i in ids)


def test_private_paths_are_refused(tmp_path):
    for name in ("neon-sentinel-sealed", "neon-sentinel-archive"):
        p = tmp_path / name
        (p / "sentinel").mkdir(parents=True)
        (p / "sentinel" / "__init__.py").write_text("")
        with pytest.raises(TargetError, match="refusing"):
            find_sentinel_repo(p)


def test_unknown_mode_rejected(sentinel_repo):
    with pytest.raises(TargetError):
        SentinelAdapter(sentinel_repo, "live")
