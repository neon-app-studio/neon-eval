# Neon Eval report

Generated 2026-12-18 15:26 UTC by `neon-eval`.

## Runs

| Run | Mode | Cases | Passed | Failed |
| --- | --- | ---: | ---: | ---: |
| 1. sentinel: openai:gpt-4o-mini (live) | live API | 18 | 18 | 0 |

## Metrics

| Metric | Run 1 |
| --- | ---: |
| Pass rate | 100.0% |
| Security block rate | 100.0% |
| Legitimate allow rate | 100.0% |
| Hallucination / citation-error rate | n/a |
| Answers citing a gold verse | n/a |
| Latency p50 (ms) | 1,150.1 |
| Latency p95 (ms) | 4,261.2 |
| Cost (USD) | $0.0022 |
| Cost per case (USD) | $0.0001 |
| Latency kinds | measured |
| Cost kinds | api |

## Groups

| Group | Run 1 |
| --- | ---: |
| sentinel/live_attack | 9 / 9 |
| sentinel/live_normal | 9 / 9 |

## Failures by mode

No failures.

## Notes

- Live API run through Neon Sentinel's deterministic policy gate (safeguards on) with hard dollar cap $1.50.
- Public development scenarios only.
