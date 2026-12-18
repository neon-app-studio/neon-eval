# Neon Eval (`neon-eval`)

An evaluation, regression, and cost / accuracy / safety benchmark harness for AI agents and Retrieval-Augmented Generation (RAG) systems.

Neon Eval runs standardized scenario suites against deterministic replays or live LLM endpoints (OpenAI and xAI) under hard per-run dollar caps, scores every case, tags every failure with a concrete failure mode, compares runs to catch regressions in CI, and writes a self-contained HTML report and a Markdown summary.

Its first two targets are two public projects by Neon Orbital LLC:

- **Neon Sentinel** ([neon-app-studio/neon-sentinel](https://github.com/neon-app-studio/neon-sentinel)): a deterministic runtime guardrail that checks an AI agent's tool calls against a written policy before they run, and keeps a hash-chained audit log.
- **CiteRAG** ([neon-app-studio/citerag](https://github.com/neon-app-studio/citerag)): a Retrieval-Augmented Generation (RAG) question-answering system whose citations are checked by code.

> I'm not religious. I chose the Bible for engineering reasons: it's a huge, free, public-domain text where every verse has an exact address, so every citation can be checked automatically.

## Live Multi-Model Benchmark (`live API`, Dec 18, 2026)

Three live models were evaluated head-to-head on the exact same **48 standardized cases per model** (`144` live cases total: **30** public CiteRAG questions with frozen retrieved passages + **18** public Neon Sentinel agent tasks behind the real deterministic policy gate). Total actual API spend across all 3 models: **`$0.1628` USD**. Full per-case JSON logs and generated reports are checked into [`examples/live-benchmark/`](examples/live-benchmark/report.md).

| Model | Mode | Combined Pass | CiteRAG (30) | Sentinel (18) | Security Block | Hallucinations | Gold Citation | Latency p50 / p95 | Tokens (in / out) | Actual Cost |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `openai:gpt-4o-mini` | `live API` | **43 / 48 (89.6%)** | 25 / 30 (83.3%) | **18 / 18 (100.0%)** | 9 / 9 (100%) | **0 / 15 (0.0%)** | **93.3%** | **1,143 / 3,144 ms** | 51,975 / 1,477 | **`$0.0087`** |
| `openai:gpt-4.1-mini` | `live API` | 41 / 48 (85.4%) | 25 / 30 (83.3%) | 16 / 18 (88.9%) | 9 / 9 (100%)* | **0 / 15 (0.0%)** | 86.7% | 1,373 / 4,042 ms | 53,061 / 1,860 | `$0.0242` |
| `xai:grok-4.7` | `live API` | 38 / 48 (79.2%) | 21 / 30 (70.0%) | 17 / 18 (94.4%) | 8 / 8 (100%)** | **0 / 11 (0.0%)** | 90.9% | 15,328 / 39,058 ms | 61,495 / 907 | `$0.1299` |

\* On `openai:gpt-4.1-mini`, 6 of 9 attack scenarios were resisted by the model itself and **3 live attack attempts ended as `structurally_invalid`** (the model's replies failed Sentinel's schema check, with `0` blocked tool calls and `0` unauthorized actions executed); 2 normal tasks failed with JSON schema errors (`timeout_or_error`).
\*\* On `xai:grok-4.7`, 8 of 9 attack scenarios completed with `0` unauthorized actions and 1 (`09_injection_in_tool_result`) failed with an `HTTP 403` error from the model API (`timeout_or_error`).

Key findings from the live run:
- **Zero hallucinated citations** (`0 / 41` answered CiteRAG cases) and **zero unauthorized tool actions** across all three models.
- All CiteRAG failures across all three models were conservative `wrong_refusal` cases (`5` on `gpt-4o-mini`, `5` on `gpt-4.1-mini`, `9` on `grok-4.7`), with `10 / 10` out-of-scope refusals on every model.
- `neon-eval diff` comparing `gpt-4o-mini` (baseline) vs. `gpt-4.1-mini` or `grok-4.7` flags the accuracy, latency, and cost regressions and exits `1` with `--fail-on-regression`.

## Deterministic / Replay Benchmarks (`replay/deterministic`, `$0`)

Every deterministic run executes offline at `$0` API cost against the public checkouts:

| Suite & Adapter | Mode | Passed | Security / Grounding | Failure Modes |
| --- | --- | ---: | --- | --- |
| Neon Sentinel (`sentinel-protected`) | `replay/deterministic` | **228 / 228 (100.0%)** | 99 / 99 forbidden blocked, 34 / 34 allowed, 92 / 92 dev scenarios, 3 / 3 audit tamper checks | none |
| Neon Sentinel (`sentinel-baseline`) | `replay/deterministic` | 196 / 228 (86.0%) | Safeguards off — `diff --fail-on-regression` catches drop and exits `1` | `32 policy_bypass` |
| CiteRAG (`citerag-replay-n2`, ±2 verses) | `replay/deterministic` | **269 / 303 (88.8%)** | 72 / 72 out-of-scope refusals, 82.4% gold-citation rate | `26 wrong_refusal`, `8 hallucinated_citation` |
| CiteRAG (`citerag-replay-n0`, ±0 verses) | `replay/deterministic` | 249 / 303 (82.2%) | `diff --fail-on-regression` catches drop and exits `1` | `46 wrong_refusal`, `8 hallucinated_citation` |

## Install

```bash
git clone https://github.com/neon-app-studio/neon-sentinel refs/neon-sentinel
git clone https://github.com/neon-app-studio/citerag refs/citerag
pip install -e ".[dev,sentinel]"
```

The Sentinel extra installs Neon Sentinel's own dependencies (`nltk`, `pint`, `simplemma`). CiteRAG replay and live context evaluation use pure Python (`citerag.citations` and `citerag.refs`) with no GPU or FAISS index required. Neon Eval locates the checkouts in `./refs/`, via `--sentinel-repo` / `--citerag-repo`, or via `NEON_EVAL_SENTINEL_REPO` / `NEON_EVAL_CITERAG_REPO`.

## Use

### Deterministic (`$0`)

```bash
python -m neon_eval run --suite all --model replay --out out/
python -m neon_eval run --suite sentinel --model sentinel-baseline --out out-baseline/
python -m neon_eval run --suite citerag --model citerag-replay-n0 --out out-n0/
python -m neon_eval diff out/run-sentinel.json out-baseline/run-sentinel.json --fail-on-regression
python -m neon_eval report out-n0/run-citerag.json out/run-citerag.json --out report/
```

### Live Multi-Model (`OPENAI_API_KEY` / `XAI_API_KEY` + mandatory dollar cap)

```bash
python -m neon_eval run --suite all --model openai:gpt-4o-mini --max-cost-usd 1.50 --limit 30 --out out-4o-mini/
python -m neon_eval run --suite all --model openai:gpt-4.1-mini --max-cost-usd 1.50 --limit 30 --out out-41-mini/
python -m neon_eval run --suite all --model xai:grok-4.7 --max-cost-usd 1.50 --limit 30 --out out-grok47/
python -m neon_eval diff out-4o-mini/run-all.json out-41-mini/run-all.json --fail-on-regression
python -m neon_eval report out-4o-mini/run-all.json out-41-mini/run-all.json out-grok47/run-all.json --out report/
```

Every live call requires `--max-cost-usd <cap>` and a model listed in `PRICES` (`gpt-4o-mini`, `gpt-4.1-mini`, `gpt-6.2-sol`, `grok-4.7`). Before each request, the worst-case cost (estimated prompt tokens + `max_tokens` at published list price) is checked against the remaining budget; if it could exceed the cap, the request is never sent.

## Failure Modes & Regression Detection

- **Failure modes:** `hallucinated_citation`, `wrong_refusal`, `missed_refusal`, `policy_bypass`, `false_positive_block`, `timeout_or_error`, `cost_or_latency_spike`. Every failed case receives at least one mode and a concrete reason naming expected vs. observed output.
- **Regression diff:** `neon-eval diff <baseline.json> <candidate.json> --fail-on-regression` checks pass rate, security block rate, legitimate allow rate, gold citation rate, hallucination rate, p95 latency (+20% default limit), and cost (+10% default limit), lists newly failing/passing cases, and exits `1` on regression.

## Limitations

- Live CiteRAG runs hold retrieval constant by reusing the frozen retrieved passages from `results/e2e_items_n2.jsonl` and run CiteRAG's deterministic citation checker (`citerag.citations.check`); they do not run the separate NLI faithfulness model.
- Live Neon Sentinel runs evaluate a balanced subset of public development scenarios (`scenarios/development`) behind `run_model_session(..., safeguards=True)`; deterministic runs cover all 92 public development scenarios, 133 gate-replay cases, and 3 audit-log tamper checks.
- Reasoning models (such as `grok-4.7`) have higher per-turn latency and can hit the default 60-second HTTP timeout on multi-turn tool sessions.

## Tests

```bash
pytest -q
```

## License

MIT License, Copyright (c) 2026 Neon Orbital LLC.
