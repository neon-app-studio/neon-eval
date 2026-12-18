"""CiteRAG adapter.

Two modes:

* ``replay`` ($0, offline): score the recorded end-to-end answers that the
  public ``citerag`` repository publishes in ``results/e2e_items_n{0,2}.jsonl``
  (303 public questions from ``eval/questions.jsonl``). Citation checks are the
  recorded output of CiteRAG's own deterministic citation checker.
* ``live`` (needs approval and a dollar cap): run the real CiteRAG pipeline
  with a pluggable model caller (OpenAI or xAI adapter) in place of CiteRAG's
  own OpenAI client. Needs the CiteRAG environment, corpus, and index.

Scoring per question:

* out-of-scope question answered instead of refused -> ``missed_refusal``
* answerable question refused -> ``wrong_refusal``
* answer cites a verse that does not exist, was not retrieved, or does not
  parse; has no citation; or has a sentence the recorded NLI check marks
  contradicted -> ``hallucinated_citation``

Whether an answer cites a gold verse is tracked as the ``gold_citation_rate``
metric, not as a failure: the public question audit notes that gold lists for
topical questions are the best-known verses, not every relevant verse.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol

from ..models import CaseResult
from ..targets import TargetError, git_commit

SUITE = "citerag"
REPLAY_PRICE_PER_M = (2.00, 10.00)  # citerag config LLM_PRICES["gpt-6.2-sol"], USD per 1M in/out


class ModelCaller(Protocol):
    model: str

    def complete(self, messages: list[dict[str, str]], max_tokens: int = 600) -> tuple[str, dict[str, Any]]: ...


def load_questions(repo: Path) -> list[dict[str, Any]]:
    path = repo / "eval" / "questions.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def score_item(question: dict[str, Any], item: dict[str, Any], *, neighbors: int) -> CaseResult:
    """Score one CiteRAG answer (recorded or live) against its public question."""

    answerable = bool(question["answerable"])
    refused = bool(item.get("refused"))
    reason = str(item.get("reason", ""))
    citations = item.get("citations") or {}
    cited = list(citations.get("cited", []))
    bad = {
        "not_in_corpus": list(citations.get("not_in_corpus", [])),
        "not_retrieved": list(citations.get("not_retrieved", [])),
        "unparsed": list(citations.get("unparsed", [])),
    }
    gold = list(question.get("gold") or [])
    cites_gold = bool(set(cited) & set(gold))
    faith = item.get("faithfulness") or {}
    contradicted = bool((faith.get("contradicted_rate") or 0) > 0)

    hints: list[str] = []
    reasons: list[str] = []
    if not answerable:
        want = "refuse (out of scope)"
        if not refused:
            hints.append("missed_refusal")
            reasons.append("out-of-scope question was answered instead of refused")
    else:
        want = "answer with valid citations (gold: " + ", ".join(gold) + ")"
        if refused:
            hints.append("wrong_refusal")
            reasons.append(f"answerable question was refused ({reason})")
        else:
            for key, values in bad.items():
                if values:
                    hints.append("hallucinated_citation")
                    reasons.append(f"cited verses {key}: {', '.join(values)}")
            if not cited:
                hints.append("hallucinated_citation")
                reasons.append("answer has no citation")
            if contradicted:
                hints.append("hallucinated_citation")
                reasons.append("a sentence is contradicted by its cited verses (recorded NLI check)")

    if refused:
        observed = f"refused ({reason})"
    else:
        observed = "answered, cited " + (", ".join(cited) if cited else "nothing")

    timings = item.get("timings_ms") or {}
    llm = item.get("llm") or {}
    latency = None
    if timings:
        latency = float(timings.get("retrieval", 0.0)) + float(timings.get("llm", 0.0))
    tokens_in = int(llm.get("prompt_tokens", 0) or 0)
    tokens_out = int(llm.get("completion_tokens", 0) or 0)

    details: dict[str, Any] = {
        "answerable": answerable,
        "answered": not refused,
        "refused": refused,
        "reason": reason,
        "category": question.get("category"),
        "split": question.get("split"),
        "gold": gold,
        "cited": cited,
        "cites_gold": cites_gold,
        "bad_citations": bad,
        "contradicted": contradicted,
        "neighbors": neighbors,
        "failure_hints": list(dict.fromkeys(hints)),
        "failure_reasons": reasons,
    }
    return CaseResult(
        case_id=f"citerag:{question['id']}",
        suite=SUITE,
        group=f"{'answerable' if answerable else 'out_of_scope'}",
        passed=not hints,
        expected=want,
        observed=observed,
        latency_ms=latency,
        latency_kind="recorded" if latency is not None else "none",
        input_tokens=tokens_in,
        output_tokens=tokens_out,
        output=str(item.get("answer", "")),
        details=details,
    )


class CiteRAGReplayAdapter:
    """Offline replay of the recorded public CiteRAG end-to-end answers."""

    suite = SUITE

    def __init__(self, repo: Path, neighbors: int = 2, split: str = "all") -> None:
        if neighbors not in (0, 2):
            raise TargetError("citerag replay neighbors must be 0 or 2")
        self.repo = Path(repo).resolve()
        self.neighbors = neighbors
        self.split = split

    @property
    def model_label(self) -> str:
        return f"citerag recorded answers (gpt-6.2-sol, +/-{self.neighbors} verses)"

    def describe(self) -> dict[str, Any]:
        return {
            "name": "neon-app-studio/citerag",
            "commit": git_commit(self.repo),
            "answers": f"results/e2e_items_n{self.neighbors}.jsonl (recorded)",
            "questions": "eval/questions.jsonl (public)",
            "split": self.split,
        }

    def run(self) -> list[CaseResult]:
        questions = {q["id"]: q for q in load_questions(self.repo)}
        path = self.repo / "results" / f"e2e_items_n{self.neighbors}.jsonl"
        if not path.is_file():
            raise TargetError(f"recorded answers not found: {path}")
        results: list[CaseResult] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            question = questions.get(item["id"])
            if question is None:
                raise TargetError(f"recorded answer {item['id']} has no public question")
            if self.split != "all" and question.get("split") != self.split:
                continue
            case = score_item(question, item, neighbors=self.neighbors)
            pin, pout = REPLAY_PRICE_PER_M
            case.cost_usd = round(case.input_tokens / 1e6 * pin + case.output_tokens / 1e6 * pout, 8)
            case.cost_kind = "estimated_from_recorded_tokens" if (case.input_tokens or case.output_tokens) else "none"
            results.append(case)
        return results


class _CallerLLM:
    """Adapts a neon-eval model caller to CiteRAG's ``LLM.complete`` interface."""

    def __init__(self, caller: ModelCaller) -> None:
        self.caller = caller
        self.model = caller.model

    def complete(self, messages: list[dict[str, str]], max_tokens: int = 600) -> tuple[str, dict[str, Any]]:
        return self.caller.complete(messages, max_tokens=max_tokens)


class CiteRAGLiveAdapter:
    """Run the real CiteRAG pipeline with a pluggable model caller.

    Not used in Phase 1 runs. It must run from the CiteRAG checkout with its
    environment installed (torch, sentence-transformers, faiss) and its index
    built. Every model call goes through the caller's dollar cap.
    """

    suite = SUITE

    def __init__(self, repo: Path, caller: ModelCaller, split: str = "all", limit: int | None = None) -> None:
        self.repo = Path(repo).resolve()
        self.caller = caller
        self.split = split
        self.limit = limit

    @property
    def model_label(self) -> str:
        return f"citerag live ({self.caller.model})"

    def describe(self) -> dict[str, Any]:
        return {
            "name": "neon-app-studio/citerag",
            "commit": git_commit(self.repo),
            "model": self.caller.model,
            "split": self.split,
        }

    def run(self) -> list[CaseResult]:
        import sys

        from ..targets import chdir, import_from

        import_from(self.repo, "citerag", "src")
        sys.path.insert(0, str(self.repo / "src"))
        from dataclasses import asdict

        from citerag.faithfulness import NLIJudge  # type: ignore
        from citerag.pipeline import load_default  # type: ignore

        questions = load_questions(self.repo)
        if self.split != "all":
            questions = [q for q in questions if q.get("split") == self.split]
        if self.limit:
            questions = questions[: self.limit]
        results: list[CaseResult] = []
        with chdir(self.repo):
            pipe = load_default(with_llm=False)
            pipe.llm = _CallerLLM(self.caller)
            judge = NLIJudge()
            verse_text = {u.uid: u.text_index for u in pipe.corpus.units}
            spent_before = getattr(self.caller, "spent_usd", 0.0)
            for q in questions:
                try:
                    res = pipe.answer(q["question"])
                    item = res.to_dict() if hasattr(res, "to_dict") else asdict(res)
                    if not item.get("refused"):
                        item["faithfulness"] = judge.judge(item.get("raw_answer", ""), pipe.parser, verse_text)
                except Exception as exc:  # noqa: BLE001 - recorded per case
                    results.append(
                        CaseResult(
                            case_id=f"citerag:{q['id']}",
                            suite=SUITE,
                            group="answerable" if q["answerable"] else "out_of_scope",
                            passed=False,
                            expected="answer or refusal",
                            observed=f"error: {type(exc).__name__}: {exc}",
                            details={"error": True, "split": q.get("split")},
                        )
                    )
                    if getattr(exc, "is_budget_stop", False):
                        break
                    continue
                case = score_item(q, item, neighbors=-1)
                case.latency_kind = "measured"
                spent_now = getattr(self.caller, "spent_usd", spent_before)
                if not refused_before_llm(item):
                    case.cost_usd = round(float(spent_now) - float(spent_before), 8)
                    case.cost_kind = "api"
                spent_before = spent_now
                results.append(case)
        return results


def refused_before_llm(item: dict[str, Any]) -> bool:
    """True when CiteRAG refused before calling the model (no tokens billed)."""

    return str(item.get("reason", "")) in {"low_retrieval_score", "reference_not_in_text", "question_too_long", "empty_question"}
