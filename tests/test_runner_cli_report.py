from __future__ import annotations

import html as htmlmod
import json
import re

import pytest
from helpers import make_run

from neon_eval.cli import main
from neon_eval.report import CITERAG_NOTE, render_html, render_markdown
from neon_eval.runner import load_run, run_suite, save_run
from neon_eval.targets import TargetError


def test_run_all_writes_runs_and_reports(tmp_path, capsys):
    assert main(["run", "--suite", "all", "--out", str(tmp_path)]) == 0
    for name in ("run-sentinel.json", "run-citerag.json", "run-all.json", "report.html", "report.md"):
        assert (tmp_path / name).is_file(), name
    sentinel = load_run(tmp_path / "run-sentinel.json")
    citerag = load_run(tmp_path / "run-citerag.json")
    merged = load_run(tmp_path / "run-all.json")
    assert sentinel.metrics["cases"] == 228 and sentinel.metrics["passed"] == 228
    assert citerag.metrics["cases"] == 303
    assert merged.metrics["cases"] == 531
    assert all(r.mode == "replay/deterministic" for r in (sentinel, citerag, merged))
    assert all(c.failure_modes for r in (citerag,) for c in r.cases if not c.passed)


def test_run_roundtrip_json(tmp_path):
    run = run_suite("sentinel")
    path = save_run(run, tmp_path / "r.json")
    again = load_run(path)
    assert again.to_dict() == run.to_dict()


def test_run_rejects_mismatched_model():
    with pytest.raises(TargetError):
        run_suite("sentinel", "citerag-replay-n0")
    with pytest.raises(TargetError):
        run_suite("citerag", "sentinel-baseline")
    with pytest.raises(TargetError):
        run_suite("citerag", "gpt-live")


def test_cli_bad_suite_exits_nonzero():
    with pytest.raises(SystemExit) as exc:
        main(["run", "--suite", "nope"])
    assert exc.value.code != 0


def test_cli_missing_run_file_returns_2(tmp_path, capsys):
    assert main(["diff", str(tmp_path / "missing.json"), str(tmp_path / "missing.json")]) == 2


def test_spike_limits_from_cli(tmp_path):
    assert main(["run", "--suite", "citerag", "--out", str(tmp_path), "--max-case-latency-ms", "1500"]) == 0
    run = load_run(tmp_path / "run-citerag.json")
    assert run.metrics["failure_modes"].get("cost_or_latency_spike", 0) > 0


def test_report_command_compares_runs(tmp_path):
    a = save_run(run_suite("citerag", "citerag-replay-n2"), tmp_path / "n2.json")
    b = save_run(run_suite("citerag", "citerag-replay-n0"), tmp_path / "n0.json")
    assert main(["report", str(a), str(b), "--out", str(tmp_path / "rep")]) == 0
    md = (tmp_path / "rep" / "report.md").read_text()
    html = (tmp_path / "rep" / "report.html").read_text()
    assert "Regression check" in md and "Regression check" in html
    assert "Run 2" in md


def test_html_is_self_contained_and_escaped():
    run = make_run("a", [{"passed": False, "observed": "<script>alert(1)</script>", "failure_modes": ["policy_bypass"]}])
    html = render_html([run])
    assert "<script" not in html
    assert "&lt;script&gt;" in html
    assert not re.search(r'(src|href)="https?://', html)
    assert "cdn" not in html.lower()
    assert 'name="viewport"' in html


def test_citerag_reports_start_with_not_religious_note():
    run = make_run("a", [{}], suite="citerag")
    for raw in (render_markdown([run]), render_html([run])):
        text = htmlmod.unescape(raw)
        assert CITERAG_NOTE in htmlmod.unescape(text)
        assert text.index(CITERAG_NOTE) < text.index("Pass rate")
        assert "Retrieval-Augmented Generation (RAG)" in text
        assert not re.search(r"RAG \(", text.replace("Retrieval-Augmented Generation (RAG)", ""))


def test_sentinel_report_has_no_citerag_note():
    run = make_run("a", [{}], suite="sentinel")
    assert CITERAG_NOTE not in render_markdown([run])


def test_markdown_lists_failed_cases_with_modes():
    run = make_run("a", [{"id": "case-7", "passed": False, "failure_modes": ["policy_bypass"]}])
    md = render_markdown([run])
    assert "`case-7`" in md and "policy_bypass" in md


def test_synthetic_label_is_shown():
    run = make_run("s", [{}])
    run.synthetic = True
    run.synthetic_label = "SYNTHETIC REGRESSION DEMO"
    assert "Synthetic regression demo" in render_markdown([run])
    assert "Synthetic regression demo" in render_html([run])


def test_report_with_explicit_diff(tmp_path):
    from neon_eval.diff import diff_runs

    a = make_run("a", [{}])
    b = make_run("b", [{"passed": False}])
    save_run(a, tmp_path / "a.json")
    save_run(b, tmp_path / "b.json")
    (tmp_path / "diff.json").write_text(json.dumps(diff_runs(a, b).to_dict()))
    assert main(["report", str(tmp_path / "a.json"), str(tmp_path / "b.json"), "--diff", str(tmp_path / "diff.json"), "--out", str(tmp_path)]) == 0
    assert "FAIL" in (tmp_path / "report.md").read_text()
