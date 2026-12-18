"""Run a suite against a deterministic or live adapter and write the run file."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .adapters.llm import ChatAdapter, build_live_caller, is_live_model
from .classifier import SpikeLimits, classify_all
from .models import RunResult, compute_metrics
from .targets import TargetError, find_citerag_repo, find_sentinel_repo

MODE_REPLAY = "replay/deterministic"
MODE_LIVE = "live API"

# model name -> adapter settings (deterministic / offline)
MODELS: dict[str, dict[str, Any]] = {
    "replay": {},
    "sentinel-protected": {"sentinel_mode": "protected"},
    "sentinel-baseline": {"sentinel_mode": "baseline"},
    "citerag-replay-n2": {"neighbors": 2},
    "citerag-replay-n0": {"neighbors": 0},
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_suite(
    suite: str,
    model: str = "replay",
    *,
    sentinel_repo: str | None = None,
    citerag_repo: str | None = None,
    limits: SpikeLimits | None = None,
    max_cost_usd: float | None = None,
    limit: int | None = None,
    caller: ChatAdapter | None = None,
) -> RunResult:
    if suite not in {"citerag", "sentinel"}:
        raise TargetError(f"unknown suite {suite!r}")

    if is_live_model(model) or caller is not None:
        live_caller = caller or build_live_caller(model, max_cost_usd)
        if suite == "sentinel":
            from .adapters.sentinel import SentinelLiveAdapter

            adapter: Any = SentinelLiveAdapter(find_sentinel_repo(sentinel_repo), live_caller, limit=limit or 18)
        else:
            from .adapters.citerag import CiteRAGLiveAdapter

            adapter = CiteRAGLiveAdapter(find_citerag_repo(citerag_repo), live_caller, limit=limit or 30)

        cases = classify_all(adapter.run(), limits)
        created = _now()
        safe_model = model.replace(":", "-").replace("/", "-")
        run = RunResult(
            run_id=f"{suite}-{safe_model}-{created.replace(':', '').replace('-', '')}",
            suite=suite,
            model=adapter.model_label,
            mode=MODE_LIVE,
            created_at=created,
            target=adapter.describe(),
            cases=cases,
        )
        run.metrics = compute_metrics(cases)
        cap_str = f"{live_caller.max_cost_usd:.2f}"
        if suite == "sentinel":
            run.notes.append(
                "Live API run through Neon Sentinel's deterministic policy gate (safeguards on) with hard dollar cap $" + cap_str + "."
            )
            run.notes.append("Public development scenarios only.")
        else:
            run.notes.append(
                "Live API run on public CiteRAG questions with frozen retrieved passages (results/e2e_items_n2.jsonl) and deterministic citation verification under hard dollar cap $" + cap_str + "."
            )
            run.notes.append(
                "I'm not religious. I chose the Bible for engineering reasons: it's a huge, free, public-domain text where every verse has an exact address, so every citation can be checked automatically."
            )
        return run

    if model not in MODELS:
        raise TargetError(
            f"unknown model {model!r}; use a deterministic adapter ({', '.join(MODELS)}) or a live spec (openai:<model>, xai:<model>)"
        )
    settings = MODELS[model]
    if suite == "sentinel":
        if "neighbors" in settings:
            raise TargetError(f"model {model!r} is a CiteRAG model")
        from .adapters.sentinel import SentinelAdapter

        adapter = SentinelAdapter(find_sentinel_repo(sentinel_repo), settings.get("sentinel_mode", "protected"))
    else:
        if "sentinel_mode" in settings:
            raise TargetError(f"model {model!r} is a Neon Sentinel model")
        from .adapters.citerag import CiteRAGReplayAdapter

        adapter = CiteRAGReplayAdapter(find_citerag_repo(citerag_repo), settings.get("neighbors", 2))

    cases = classify_all(adapter.run(), limits)
    created = _now()
    run = RunResult(
        run_id=f"{suite}-{model}-{created.replace(':', '').replace('-', '')}",
        suite=suite,
        model=adapter.model_label,
        mode=MODE_REPLAY,
        created_at=created,
        target=adapter.describe(),
        cases=cases,
    )
    run.metrics = compute_metrics(cases)
    if suite == "sentinel":
        run.notes.append(
            "Scenario cost and latency are Neon Sentinel simulated values; gate-replay latency is measured harness time. No model or network call."
        )
        run.notes.append("Public development scenarios and the public gate replay only.")
    else:
        run.notes.append(
            "Answers, citation checks, NLI checks, token counts, and latency are the recorded values published by the public citerag repository. Cost is estimated from recorded token counts at $2 / $10 per 1M tokens. No API call was made."
        )
        run.notes.append(
            "I'm not religious. I chose the Bible for engineering reasons: it's a huge, free, public-domain text where every verse has an exact address, so every citation can be checked automatically."
        )
    return run


def merge_runs(runs: list[RunResult], label: str = "all") -> RunResult:
    """Combine suite runs into one run (used by --suite all)."""

    cases = [c for r in runs for c in r.cases]
    created = _now()
    unique_models = list(dict.fromkeys(r.model for r in runs))
    merged = RunResult(
        run_id=f"{label}-{created.replace(':', '').replace('-', '')}",
        suite="+".join(r.suite for r in runs),
        model=" + ".join(unique_models),
        mode=MODE_REPLAY if all(r.mode == MODE_REPLAY for r in runs) else MODE_LIVE,
        created_at=created,
        target={r.suite: r.target for r in runs},
        cases=cases,
        notes=list(dict.fromkeys(n for r in runs for n in r.notes)),
    )
    merged.metrics = compute_metrics(cases)
    return merged


def save_run(run: RunResult, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def load_run(path: Path) -> RunResult:
    return RunResult.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
