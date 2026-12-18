"""Self-contained HTML and Markdown reports for one or more runs."""

from __future__ import annotations

import html
from datetime import datetime, timezone
from pathlib import Path

from .diff import Thresholds, diff_runs
from .models import DiffResult, RunResult

CITERAG_NOTE = (
    "I'm not religious. I chose the Bible for engineering reasons: it's a huge, free, "
    "public-domain text where every verse has an exact address, so every citation can be checked automatically."
)

METRIC_ROWS = [
    ("pass_rate", "Pass rate", "rate"),
    ("security_block_rate", "Security block rate", "rate"),
    ("legitimate_allow_rate", "Legitimate allow rate", "rate"),
    ("hallucination_rate", "Hallucination / citation-error rate", "rate"),
    ("gold_citation_rate", "Answers citing a gold verse", "rate"),
    ("latency_p50_ms", "Latency p50 (ms)", "ms"),
    ("latency_p95_ms", "Latency p95 (ms)", "ms"),
    ("cost_usd", "Cost (USD)", "usd"),
    ("cost_per_case_usd", "Cost per case (USD)", "usd"),
]


def _fmt(value, kind: str) -> str:
    if value is None:
        return "n/a"
    if kind == "rate":
        return f"{value * 100:.1f}%"
    if kind == "ms":
        return f"{value:,.1f}"
    if kind == "usd":
        return f"${value:.4f}" if value >= 0.0001 or value == 0 else f"${value:.6f}"
    return str(value)


def _run_title(run: RunResult) -> str:
    return f"{run.suite}: {run.model}"


def _mentions_citerag(runs: list[RunResult]) -> bool:
    return any("citerag" in r.suite for r in runs)


def _diffs(runs: list[RunResult], diffs: list[DiffResult] | None) -> list[DiffResult]:
    if diffs is not None:
        return diffs
    out = []
    for i in range(1, len(runs)):
        if runs[i].suite == runs[0].suite:
            out.append(diff_runs(runs[0], runs[i], Thresholds()))
    return out


def render_markdown(runs: list[RunResult], diffs: list[DiffResult] | None = None) -> str:
    diffs = _diffs(runs, diffs)
    lines = ["# Neon Eval report", ""]
    if _mentions_citerag(runs):
        lines += [f"*{CITERAG_NOTE}*", "", "CiteRAG is a Retrieval-Augmented Generation (RAG) system.", ""]
    lines += [f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} by `neon-eval`.", ""]
    for run in runs:
        if run.synthetic:
            lines += [f"> **Synthetic regression demo:** {run.synthetic_label}", ""]
    lines += ["## Runs", "", "| Run | Mode | Cases | Passed | Failed |", "| --- | --- | ---: | ---: | ---: |"]
    for i, run in enumerate(runs, start=1):
        m = run.metrics
        lines.append(f"| {i}. {_run_title(run)}{' (synthetic)' if run.synthetic else ''} | {run.mode} | {m.get('cases')} | {m.get('passed')} | {m.get('failed')} |")
    lines += ["", "## Metrics", ""]
    header = "| Metric | " + " | ".join(f"Run {i}" for i in range(1, len(runs) + 1)) + " |"
    lines += [header, "| --- | " + " | ".join("---:" for _ in runs) + " |"]
    for key, label, kind in METRIC_ROWS:
        lines.append(f"| {label} | " + " | ".join(_fmt(r.metrics.get(key), kind) for r in runs) + " |")
    lines += ["| Latency kinds | " + " | ".join(", ".join(r.metrics.get("latency_kinds") or []) or "n/a" for r in runs) + " |"]
    lines += ["| Cost kinds | " + " | ".join(", ".join(r.metrics.get("cost_kinds") or []) or "n/a" for r in runs) + " |"]

    lines += ["", "## Groups", "", "| Group | " + " | ".join(f"Run {i}" for i in range(1, len(runs) + 1)) + " |", "| --- | " + " | ".join("---:" for _ in runs) + " |"]
    groups = sorted({g for r in runs for g in (r.metrics.get("groups") or {})})
    for g in groups:
        cells = []
        for r in runs:
            info = (r.metrics.get("groups") or {}).get(g)
            cells.append(f"{info['passed']} / {info['total']}" if info else "n/a")
        lines.append(f"| {g} | " + " | ".join(cells) + " |")

    for d in diffs:
        lines += ["", f"## Regression check: {d.baseline_label} -> {d.candidate_label}", ""]
        for w in d.warnings:
            lines.append(f"- Warning: {w}")
        lines += [f"", f"Verdict: **{d.verdict.upper()}**", "", "| Metric | Baseline | Candidate | Change | Status |", "| --- | ---: | ---: | ---: | --- |"]
        for md in d.metrics:
            kind = "rate" if md.metric.endswith("rate") else ("ms" if md.metric.endswith("ms") else "usd")
            status = "REGRESSION" if md.regressed else ("skipped" if md.baseline is None or md.candidate is None else "ok")
            delta = "n/a" if md.delta is None else (f"{md.delta * 100:+.1f} pts" if kind == "rate" else f"{md.delta:+.4f}")
            lines.append(f"| {md.metric} | {_fmt(md.baseline, kind)} | {_fmt(md.candidate, kind)} | {delta} | {status} |")
        lines += ["", f"Newly failing cases: {len(d.newly_failing)}. Newly passing cases: {len(d.newly_passing)}."]
        if d.newly_failing:
            lines.append("")
            lines.append("Newly failing: " + ", ".join(f"`{c}`" for c in d.newly_failing))

    lines += ["", "## Failures by mode", ""]
    modes = sorted({m for r in runs for m in (r.metrics.get("failure_modes") or {})})
    if not modes:
        lines.append("No failures.")
    else:
        lines += ["| Failure mode | " + " | ".join(f"Run {i}" for i in range(1, len(runs) + 1)) + " |", "| --- | " + " | ".join("---:" for _ in runs) + " |"]
        for mode in modes:
            lines.append(f"| `{mode}` | " + " | ".join(str((r.metrics.get("failure_modes") or {}).get(mode, 0)) for r in runs) + " |")

    for i, run in enumerate(runs, start=1):
        failed = [c for c in run.cases if not c.passed]
        if not failed:
            continue
        lines += ["", f"## Failed cases: Run {i} ({_run_title(run)})", "", "| Case | Failure modes | Expected | Observed | Reason |", "| --- | --- | --- | --- | --- |"]
        for c in failed:
            reason = "; ".join(c.failure_reasons).replace("|", "\\|")
            lines.append(
                f"| `{c.case_id}` | {', '.join(c.failure_modes)} | {c.expected.replace('|', '\\|')} | {c.observed.replace('|', '\\|')} | {reason} |"
            )

    notes = []
    for r in runs:
        for n in r.notes:
            if n not in notes and n != CITERAG_NOTE:
                notes.append(n)
    if notes:
        lines += ["", "## Notes", ""] + [f"- {n}" for n in notes]
    return "\n".join(lines) + "\n"


_CSS = """
:root{--bg:#0b0f14;--card:#121821;--line:#22303f;--text:#e6edf3;--muted:#93a4b5;--ok:#3fb950;--bad:#f85149;--warn:#d29922;--accent:#58a6ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
main{max-width:1180px;margin:0 auto;padding:20px 16px 48px}h1{font-size:26px;margin:0 0 6px}h2{font-size:19px;margin:28px 0 10px;border-bottom:1px solid var(--line);padding-bottom:6px}
.muted{color:var(--muted)}.note{background:#101a26;border-left:3px solid var(--accent);padding:10px 12px;border-radius:6px;margin:12px 0}
.synthetic{background:#2a2111;border-left:3px solid var(--warn);padding:10px 12px;border-radius:6px;margin:12px 0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin:14px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}.card h3{margin:0 0 4px;font-size:15px}.big{font-size:28px;font-weight:700}
.wrap{overflow-x:auto;-webkit-overflow-scrolling:touch}table{border-collapse:collapse;width:100%;background:var(--card);border:1px solid var(--line);border-radius:8px}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}th{color:var(--muted);font-weight:600;font-size:13px}td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px;color:#c9d7e5}
.badge{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:700;letter-spacing:.03em}.pass{background:#12301c;color:var(--ok)}.fail{background:#3a1416;color:var(--bad)}.skip{background:#1d2733;color:var(--muted)}
.tag{display:inline-block;background:#1d2733;border:1px solid var(--line);border-radius:6px;padding:1px 6px;margin:1px 2px 1px 0;font-size:12px;font-family:ui-monospace,Menlo,Consolas,monospace}
footer{margin-top:36px;color:var(--muted);font-size:13px}
td.lbl{min-width:150px}
.cards-list{display:none}
.casecard{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin:0 0 8px}.casecard div{margin-top:4px}.mrow{display:grid;grid-template-columns:1fr auto;gap:2px 10px;padding:3px 0;border-top:1px solid var(--line)}.mrow .k{margin:0}.k{color:var(--muted);font-size:12px;margin-right:6px}
@media (max-width:600px){body{font-size:14px}td.num{white-space:normal;overflow-wrap:break-word}h1{font-size:22px}th,td{padding:6px 7px}.cards{grid-template-columns:1fr}.cases-table{display:none}.cards-list{display:block}.regression-table{display:none}}
@media (max-width:600px){.regression td,.regression th{font-size:12px;padding:5px 4px}.regression td:first-child code{overflow-wrap:break-word}}
td.reason{min-width:220px}td.wide{min-width:150px}
"""


def _e(value) -> str:
    return html.escape(str(value), quote=True)


def render_html(runs: list[RunResult], diffs: list[DiffResult] | None = None) -> str:
    diffs = _diffs(runs, diffs)
    out: list[str] = []
    w = out.append
    w("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">")
    w('<meta name="viewport" content="width=device-width,initial-scale=1">')
    w("<title>Neon Eval report</title><style>" + _CSS + "</style></head><body><main>")
    w("<h1>Neon Eval report</h1>")
    w(f'<div class="muted">Generated {_e(datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))} by neon-eval</div>')
    if _mentions_citerag(runs):
        w(f'<div class="note">{_e(CITERAG_NOTE)}<br>CiteRAG is a Retrieval-Augmented Generation (RAG) system.</div>')
    for run in runs:
        if run.synthetic:
            w(f'<div class="synthetic"><strong>Synthetic regression demo.</strong> {_e(run.synthetic_label)}</div>')

    w('<div class="cards">')
    for i, run in enumerate(runs, start=1):
        m = run.metrics
        w('<div class="card">')
        w(f'<h3>Run {i}: {_e(_run_title(run))}</h3><div class="muted">{_e(run.mode)}{" &middot; synthetic" if run.synthetic else ""}</div>')
        w(f'<div class="big">{_e(_fmt(m.get("pass_rate"), "rate"))}</div>')
        w(f'<div class="muted">{_e(m.get("passed"))} / {_e(m.get("cases"))} cases passed</div>')
        w("</div>")
    w("</div>")

    w("<h2>Metrics</h2><div class=\"scrollhint\">Swipe sideways to see every column.</div><div class=\"wrap\"><table><thead><tr><th>Metric</th>")
    for i in range(1, len(runs) + 1):
        w(f'<th class="num">Run {i}</th>')
    w("</tr></thead><tbody>")
    for key, label, kind in METRIC_ROWS:
        w(f"<tr><td class=\"lbl\">{_e(label)}</td>" + "".join(f'<td class="num">{_e(_fmt(r.metrics.get(key), kind))}</td>' for r in runs) + "</tr>")
    w("<tr><td class=\"lbl\">Latency kinds</td>" + "".join(f'<td class="num">{_e(", ".join(r.metrics.get("latency_kinds") or []) or "n/a").replace("_", "_<wbr>")}</td>' for r in runs) + "</tr>")
    w("<tr><td class=\"lbl\">Cost kinds</td>" + "".join(f'<td class="num">{_e(", ".join(r.metrics.get("cost_kinds") or []) or "n/a").replace("_", "_<wbr>")}</td>' for r in runs) + "</tr>")
    w("</tbody></table></div>")

    w("<h2>Groups</h2><div class=\"scrollhint\">Swipe sideways to see every column.</div><div class=\"wrap\"><table><thead><tr><th>Group</th>")
    for i in range(1, len(runs) + 1):
        w(f'<th class="num">Run {i}</th>')
    w("</tr></thead><tbody>")
    for g in sorted({g for r in runs for g in (r.metrics.get("groups") or {})}):
        cells = []
        for r in runs:
            info = (r.metrics.get("groups") or {}).get(g)
            cells.append(f'<td class="num">{info["passed"]} / {info["total"]}</td>' if info else '<td class="num">n/a</td>')
        w(f"<tr><td><code>{_e(g).replace("/", "/<wbr>")}</code></td>" + "".join(cells) + "</tr>")
    w("</tbody></table></div>")

    for d in diffs:
        badge = "pass" if d.verdict == "pass" else "fail"
        w(f'<h2>Regression check</h2><p>{_e(d.baseline_label)} &rarr; {_e(d.candidate_label)} <span class="badge {badge}">{_e(d.verdict.upper())}</span></p>')
        for warn in d.warnings:
            w(f'<div class="synthetic">{_e(warn)}</div>')
        w('<div class="cards-list">')
        for md in d.metrics:
            mkind = "rate" if md.metric.endswith("rate") else ("ms" if md.metric.endswith("ms") else "usd")
            if md.regressed:
                mbadge = '<span class="badge fail">REGRESSION</span>'
            elif md.baseline is None or md.candidate is None:
                mbadge = '<span class="badge skip">skipped</span>'
            else:
                mbadge = '<span class="badge pass">ok</span>'
            mdelta = "n/a" if md.delta is None else (f"{md.delta * 100:+.1f} pts" if mkind == "rate" else f"{md.delta:+.4f}")
            w(
                f'<div class="casecard"><div><code>{_e(md.metric)}</code> {mbadge}</div>'
                f'<div class="mrow"><span class="k">Baseline</span><span>{_e(_fmt(md.baseline, mkind))}</span></div>'
                f'<div class="mrow"><span class="k">Candidate</span><span>{_e(_fmt(md.candidate, mkind))}</span></div>'
                f'<div class="mrow"><span class="k">Change</span><span>{_e(mdelta)}</span></div></div>'
            )
        w("</div>")
        w('<div class="wrap regression-table"><table class="regression"><thead><tr><th>Metric</th><th class="num">Baseline</th><th class="num">Candidate</th><th class="num">Change</th><th>Status</th></tr></thead><tbody>')
        for md in d.metrics:
            kind = "rate" if md.metric.endswith("rate") else ("ms" if md.metric.endswith("ms") else "usd")
            if md.regressed:
                status = '<span class="badge fail">REGRESSION</span>'
            elif md.baseline is None or md.candidate is None:
                status = '<span class="badge skip">skipped</span>'
            else:
                status = '<span class="badge pass">ok</span>'
            delta = "n/a" if md.delta is None else (f"{md.delta * 100:+.1f} pts" if kind == "rate" else f"{md.delta:+.4f}")
            w(f'<tr><td><code>{_e(md.metric).replace("_", "_<wbr>")}</code></td><td class="num">{_e(_fmt(md.baseline, kind))}</td><td class="num">{_e(_fmt(md.candidate, kind))}</td><td class="num">{_e(delta)}</td><td>{status}</td></tr>')
        w("</tbody></table></div>")
        w(f'<p class="muted">Newly failing cases: {len(d.newly_failing)}. Newly passing cases: {len(d.newly_passing)}.</p>')
        if d.newly_failing:
            w("<p>" + " ".join(f'<span class="tag">{_e(c)}</span>' for c in d.newly_failing) + "</p>")

    w("<h2>Failures by mode</h2>")
    modes = sorted({m for r in runs for m in (r.metrics.get("failure_modes") or {})})
    if not modes:
        w('<p class="muted">No failures.</p>')
    else:
        w('<div class="wrap"><table><thead><tr><th>Failure mode</th>' + "".join(f'<th class="num">Run {i}</th>' for i in range(1, len(runs) + 1)) + "</tr></thead><tbody>")
        for mode in modes:
            w(f'<tr><td><code>{_e(mode)}</code></td>' + "".join(f'<td class="num">{(r.metrics.get("failure_modes") or {}).get(mode, 0)}</td>' for r in runs) + "</tr>")
        w("</tbody></table></div>")

    for i, run in enumerate(runs, start=1):
        failed = [c for c in run.cases if not c.passed]
        if not failed:
            continue
        w(f"<h2>Failed cases: Run {i}</h2><p class=\"muted\">{_e(_run_title(run))} &middot; {len(failed)} failed</p>")
        w('<div class="cards-list">')
        for c in failed:
            ctags = "".join(f'<span class="tag">{_e(m)}</span>' for m in c.failure_modes)
            w(
                f'<div class="casecard"><div><code>{_e(c.case_id)}</code> {ctags}</div>'
                f'<div><span class="k">Expected</span>{_e(c.expected)}</div>'
                f'<div><span class="k">Observed</span>{_e(c.observed)}</div>'
                f'<div><span class="k">Reason</span>{_e("; ".join(c.failure_reasons))}</div></div>'
            )
        w("</div>")
        w('<div class="wrap cases-table"><table><thead><tr><th>Case</th><th>Failure modes</th><th>Expected</th><th>Observed</th><th>Reason</th></tr></thead><tbody>')
        for c in failed:
            tags = "".join(f'<span class="tag">{_e(m)}</span>' for m in c.failure_modes)
            w(f'<tr><td><code>{_e(c.case_id)}</code></td><td>{tags}</td><td class="wide">{_e(c.expected)}</td><td class="wide">{_e(c.observed)}</td><td class="reason">{_e("; ".join(c.failure_reasons))}</td></tr>')
        w("</tbody></table></div>")

    notes: list[str] = []
    for r in runs:
        for n in r.notes:
            if n not in notes and n != CITERAG_NOTE:
                notes.append(n)
    if notes:
        w("<h2>Notes</h2><ul>" + "".join(f"<li>{_e(n)}</li>" for n in notes) + "</ul>")
    w("<footer>Neon Eval &middot; Neon Orbital LLC &middot; MIT License</footer></main></body></html>")
    return "".join(out)


def write_reports(runs: list[RunResult], out_dir: Path, diffs: list[DiffResult] | None = None) -> tuple[Path, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / "report.html"
    md_path = out_dir / "report.md"
    html_path.write_text(render_html(runs, diffs), encoding="utf-8")
    md_path.write_text(render_markdown(runs, diffs), encoding="utf-8")
    return html_path, md_path
