"""Command line: python -m neon_eval run|diff|report."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .adapters.llm import LiveCallError, build_live_caller, is_live_model
from .classifier import SpikeLimits
from .diff import Thresholds, diff_runs, format_diff
from .report import write_reports
from .runner import MODELS, load_run, merge_runs, run_suite, save_run
from .targets import TargetError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="neon-eval", description="Evaluation and regression harness for AI agents and RAG systems.")
    parser.add_argument("--version", action="version", version=f"neon-eval {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Run a deterministic or live suite and write run JSON plus reports.")
    run.add_argument("--suite", choices=("citerag", "sentinel", "all"), required=True)
    run.add_argument(
        "--model",
        default="replay",
        help=f"Deterministic adapter ({', '.join(MODELS)}) or live model spec (openai:<model>, xai:<model>).",
    )
    run.add_argument("--max-cost-usd", type=float, default=None, help="Hard USD spend cap (required for live models).")
    run.add_argument("--limit", type=int, default=None, help="Optional case count limit for live suites.")
    run.add_argument("--out", default="out", help="Output directory.")
    run.add_argument("--sentinel-repo", default=None, help="Path to the public neon-sentinel checkout.")
    run.add_argument("--citerag-repo", default=None, help="Path to the public citerag checkout.")
    run.add_argument("--max-case-latency-ms", type=float, default=None, help="Tag cases over this latency as cost_or_latency_spike.")
    run.add_argument("--max-case-cost-usd", type=float, default=None, help="Tag cases over this cost as cost_or_latency_spike.")

    diff = sub.add_parser("diff", help="Compare a baseline run with a candidate run.")
    diff.add_argument("baseline")
    diff.add_argument("candidate")
    diff.add_argument("--fail-on-regression", action="store_true", help="Exit 1 when any metric regressed.")
    diff.add_argument("--out", default=None, help="Optional directory for diff.json.")
    diff.add_argument("--pass-rate-threshold", type=float, default=0.0)
    diff.add_argument("--security-threshold", type=float, default=0.0)
    diff.add_argument("--hallucination-threshold", type=float, default=0.0)
    diff.add_argument("--latency-threshold", type=float, default=0.20, help="Allowed relative p95 latency increase.")
    diff.add_argument("--cost-threshold", type=float, default=0.10, help="Allowed relative cost increase.")

    report = sub.add_parser("report", help="Write report.html and report.md for one or more runs.")
    report.add_argument("runs", nargs="+")
    report.add_argument("--out", default="out")
    report.add_argument("--diff", default=None, help="Optional diff.json to show instead of computing diffs against the first run.")
    return parser


def _summary(run) -> str:
    m = run.metrics
    parts = [f"{run.suite} [{run.model}; {run.mode}]: {m['passed']} / {m['cases']} passed"]
    if m.get("security_block_rate") is not None:
        parts.append(f"security block {m['security_blocked']} / {m['security_must_block']}")
    if m.get("legitimate_allow_rate") is not None:
        parts.append(f"legitimate allow {m['legitimate_allowed']} / {m['legitimate_must_allow']}")
    if m.get("hallucination_rate") is not None:
        parts.append(f"hallucination {m['hallucinated_cases']} / {m['answered_cases']} answered")
    if m.get("latency_p50_ms") is not None:
        parts.append(f"p50 {m['latency_p50_ms']:.1f} ms")
    if m.get("latency_p95_ms") is not None:
        parts.append(f"p95 {m['latency_p95_ms']:.1f} ms")
    if m.get("input_tokens") or m.get("output_tokens"):
        parts.append(f"tokens {m['input_tokens']}in/{m['output_tokens']}out")
    parts.append("cost $" + f"{m['cost_usd']:.4f}")
    return "; ".join(parts)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "run":
            limits = SpikeLimits(args.max_case_latency_ms, args.max_case_cost_usd)
            suites = ["sentinel", "citerag"] if args.suite == "all" else [args.suite]
            shared_caller = build_live_caller(args.model, args.max_cost_usd) if is_live_model(args.model) else None
            runs = [
                run_suite(
                    s,
                    args.model,
                    sentinel_repo=args.sentinel_repo,
                    citerag_repo=args.citerag_repo,
                    limits=limits,
                    max_cost_usd=args.max_cost_usd,
                    limit=args.limit,
                    caller=shared_caller,
                )
                for s in suites
            ]
            out = Path(args.out)
            written = []
            for run in runs:
                written.append(save_run(run, out / f"run-{run.suite}.json"))
                print(_summary(run))
            report_runs = runs
            if len(runs) > 1:
                merged = merge_runs(runs, label=args.model.replace(":", "-"))
                written.append(save_run(merged, out / "run-all.json"))
                report_runs = [merged]
            html_path, md_path = write_reports(report_runs, out, diffs=[])
            for path in [*written, html_path, md_path]:
                print(f"wrote {path}")
            return 0

        if args.command == "diff":
            baseline = load_run(Path(args.baseline))
            candidate = load_run(Path(args.candidate))
            thresholds = Thresholds(
                pass_rate=args.pass_rate_threshold,
                security_block_rate=args.security_threshold,
                hallucination_rate=args.hallucination_threshold,
                latency_p95_rel=args.latency_threshold,
                cost_rel=args.cost_threshold,
            )
            result = diff_runs(baseline, candidate, thresholds)
            print(format_diff(result))
            if args.out:
                out = Path(args.out)
                out.mkdir(parents=True, exist_ok=True)
                (out / "diff.json").write_text(json.dumps(result.to_dict(), indent=2) + "\n", encoding="utf-8")
                print(f"wrote {out / 'diff.json'}")
            if args.fail_on_regression and result.verdict == "fail":
                return 1
            return 0

        if args.command == "report":
            runs = [load_run(Path(p)) for p in args.runs]
            diffs = None
            if args.diff:
                from .models import DiffResult

                diffs = [DiffResult.from_dict(json.loads(Path(args.diff).read_text(encoding="utf-8")))]
            html_path, md_path = write_reports(runs, Path(args.out), diffs)
            print(f"wrote {html_path}")
            print(f"wrote {md_path}")
            return 0
    except (TargetError, LiveCallError, OSError, ValueError, KeyError) as exc:
        print(f"neon-eval: {exc}", file=sys.stderr)
        return 2
    return 2
