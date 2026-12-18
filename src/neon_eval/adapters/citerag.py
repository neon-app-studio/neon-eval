"""CiteRAG adapter.

Two modes:

* replay ($0, offline): score the recorded end-to-end answers that the public
  citerag repository publishes in results/e2e_items_n{0,2}.jsonl (303 public
  questions from eval/questions.jsonl). Citation checks are the recorded output
  of CiteRAG's own deterministic citation checker.
* live (requires a positive dollar cap): run a live OpenAI or xAI model on
  CiteRAG's public questions using the exact retrieved passages published in
  results/e2e_items_n2.jsonl (holding retrieval constant across models),
  CiteRAG's exact system prompt, and CiteRAG's own deterministic citation
  verifier (citerag.citations.check).

Scoring per question:

* out-of-scope question answered instead of refused -> missed_refusal
* answerable question refused -> wrong_refusal
* answer cites a verse that does not exist, was not retrieved, or does not
  parse; has no citation; or has a sentence the recorded NLI check marks
  contradicted -> hallucinated_citation

Whether an answer cites a gold verse is tracked as the gold_citation_rate
metric, not as a failure: the public question audit notes that gold lists for
topical questions are the best-known verses, not every relevant verse.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Protocol

from ..models import CaseResult
from ..targets import TargetError, git_commit, import_from

SUITE = "citerag"
CITERAG_NOT_FOUND = "NOT_FOUND"
CITERAG_SYSTEM_PROMPT = """You answer questions using ONLY the King James Version passages provided.
Rules:
1. End every sentence that states something from the passages with a citation in square brackets, using the reference as written, e.g. [John 3:16] or [Proverbs 3:5-6]. You may cite one verse inside a passage range, e.g. [Matthew 6:9].
2. Use only what the passages say. No outside knowledge.
3. If the passages do not answer the question, if the question is about something outside this text, or if it rests on a false premise, reply with exactly: NOT_FOUND
4. Be concise: at most 5 sentences. Short quotes are welcome."""
REPLAY_PRICE_PER_M = (2.00, 10.00)  # citerag config LLM_PRICES["gpt-6.2-sol"], USD per 1M in/out

# Standard 66-book KJV mapping for citerag.refs.RefParser (code -> (display name, order)).
KJV_BOOKS: dict[str, tuple[str, int]] = {
    code: (name, idx)
    for idx, (code, name) in enumerate(
        [
            ("GEN", "Genesis"), ("EXO", "Exodus"), ("LEV", "Leviticus"), ("NUM", "Numbers"),
            ("DEU", "Deuteronomy"), ("JOS", "Joshua"), ("JDG", "Judges"), ("RUT", "Ruth"),
            ("1SA", "1 Samuel"), ("2SA", "2 Samuel"), ("1KI", "1 Kings"), ("2KI", "2 Kings"),
            ("1CH", "1 Chronicles"), ("2CH", "2 Chronicles"), ("EZR", "Ezra"), ("NEH", "Nehemiah"),
            ("EST", "Esther"), ("JOB", "Job"), ("PSA", "Psalms"), ("PRO", "Proverbs"),
            ("ECC", "Ecclesiastes"), ("SNG", "Song of Solomon"), ("ISA", "Isaiah"), ("JER", "Jeremiah"),
            ("LAM", "Lamentations"), ("EZK", "Ezekiel"), ("DAN", "Daniel"), ("HOS", "Hosea"),
            ("JOL", "Joel"), ("AMO", "Amos"), ("OBA", "Obadiah"), ("JON", "Jonah"),
            ("MIC", "Micah"), ("NAM", "Nahum"), ("HAB", "Habakkuk"), ("ZEP", "Zephaniah"),
            ("HAG", "Haggai"), ("ZEC", "Zechariah"), ("MAL", "Malachi"), ("MAT", "Matthew"),
            ("MRK", "Mark"), ("LUK", "Luke"), ("JHN", "John"), ("ACT", "Acts"),
            ("ROM", "Romans"), ("1CO", "1 Corinthians"), ("2CO", "2 Corinthians"), ("GAL", "Galatians"),
            ("EPH", "Ephesians"), ("PHP", "Philippians"), ("COL", "Colossians"), ("1TH", "1 Thessalonians"),
            ("2TH", "2 Thessalonians"), ("1TI", "1 Timothy"), ("2TI", "2 Timothy"), ("TIT", "Titus"),
            ("PHM", "Philemon"), ("HEB", "Hebrews"), ("JAS", "James"), ("1PE", "1 Peter"),
            ("2PE", "2 Peter"), ("1JN", "1 John"), ("2JN", "2 John"), ("3JN", "3 John"),
            ("JUD", "Jude"), ("REV", "Revelation"),
        ],
        start=1,
    )
}


class ModelCaller(Protocol):
    model: str

    def complete(self, messages: list[dict[str, str]], max_tokens: int = 600) -> tuple[str, dict[str, Any]]: ...


def load_questions(repo: Path) -> list[dict[str, Any]]:
    path = repo / "eval" / "questions.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_recorded_items(repo: Path, neighbors: int = 2) -> list[dict[str, Any]]:
    path = repo / "results" / f"e2e_items_n{neighbors}.jsonl"
    if not path.is_file():
        raise TargetError(f"recorded answers not found: {path}")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def select_balanced_items(items: list[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    """Deterministic balanced subset (~2/3 answerable across categories, ~1/3 out-of-scope reaching LLM)."""

    if limit is None or limit <= 0 or limit >= len(items):
        return list(items)
    oos_target = max(1, round(limit / 3))
    ans_target = max(1, limit - oos_target)

    oos_llm = sorted(
        [i for i in items if not i.get("answerable") and not refused_before_llm(i) and i.get("context")],
        key=lambda x: str(x["id"]),
    )
    oos_ids = {i["id"] for i in oos_llm}
    oos_rest = sorted(
        [i for i in items if not i.get("answerable") and i["id"] not in oos_ids],
        key=lambda x: str(x["id"]),
    )
    selected_oos = (oos_llm + oos_rest)[:oos_target]

    by_cat: dict[str, list[dict[str, Any]]] = {}
    for item in sorted((i for i in items if i.get("answerable") and i.get("context")), key=lambda x: str(x["id"])):
        by_cat.setdefault(str(item.get("category", "other")), []).append(item)
    cats = sorted(by_cat)
    selected_ans: list[dict[str, Any]] = []
    idx = 0
    while len(selected_ans) < ans_target and cats:
        progressed = False
        for cat in cats:
            bucket = by_cat[cat]
            if idx < len(bucket) and len(selected_ans) < ans_target:
                selected_ans.append(bucket[idx])
                progressed = True
        if not progressed:
            break
        idx += 1

    return selected_ans + selected_oos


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
        group="answerable" if answerable else "out_of_scope",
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
        items = load_recorded_items(self.repo, self.neighbors)
        results: list[CaseResult] = []
        for item in items:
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


class CiteRAGLiveAdapter:
    """Run a live OpenAI or xAI model on CiteRAG's public questions & retrieved passages.

    Uses the exact retrieved passages published in results/e2e_items_n2.jsonl
    so retrieval is held 100% constant across models, plus CiteRAG's own
    SYSTEM_PROMPT and deterministic citation checker (citerag.citations.check).
    Every live model call goes through the caller's hard max_cost_usd cap.
    """

    suite = SUITE

    def __init__(
        self,
        repo: Path,
        caller: ModelCaller,
        *,
        split: str = "all",
        limit: int | None = None,
        neighbors: int = 2,
    ) -> None:
        self.repo = Path(repo).resolve()
        self.caller = caller
        self.split = split
        self.limit = limit
        self.neighbors = neighbors

    @property
    def model_label(self) -> str:
        spec = getattr(self.caller, "spec", self.caller.model)
        return f"{spec} (live)"

    def describe(self) -> dict[str, Any]:
        return {
            "name": "neon-app-studio/citerag",
            "commit": git_commit(self.repo),
            "model": getattr(self.caller, "spec", self.caller.model),
            "retrieval_context": f"results/e2e_items_n{self.neighbors}.jsonl (frozen public passages)",
            "split": self.split,
            "limit": self.limit,
        }

    def run(self) -> list[CaseResult]:
        import_from(self.repo, "citerag", "src")
        from citerag import config as cr_config  # type: ignore
        from citerag.citations import check, strip_bad_citations  # type: ignore
        from citerag.refs import RefParser  # type: ignore

        questions = {q["id"]: q for q in load_questions(self.repo)}
        all_items = load_recorded_items(self.repo, self.neighbors)
        if self.split != "all":
            all_items = [i for i in all_items if i.get("split") == self.split]
        known_corpus_uids = {u for i in all_items for p in (i.get("context") or []) for u in p.get("uids", [])}
        selected = select_balanced_items(all_items, self.limit)
        parser = RefParser(KJV_BOOKS)

        results: list[CaseResult] = []
        for rec in selected:
            q = questions[rec["id"]]
            context = rec.get("context") or []
            if refused_before_llm(rec) or not context:
                item = {
                    "refused": True,
                    "reason": rec.get("reason", "low_retrieval_score"),
                    "answer": cr_config.REFUSAL_TEXT,
                    "citations": {},
                    "timings_ms": {"retrieval": 0.0, "llm": 0.0},
                    "llm": {"prompt_tokens": 0, "completion_tokens": 0},
                }
                case = score_item(q, item, neighbors=self.neighbors)
                case.latency_kind = "measured"
                case.cost_usd = 0.0
                case.cost_kind = "api"
                results.append(case)
                continue

            body = "\n".join(f"[{p['label']}] {p['prompt_text']}" for p in context)
            messages = [
                {"role": "system", "content": CITERAG_SYSTEM_PROMPT},
                {"role": "user", "content": f"Passages:\n{body}\n\nQuestion: {q['question']}"},
            ]
            t0 = time.perf_counter()
            try:
                raw, usage = self.caller.complete(messages, max_tokens=600)
            except Exception as exc:  # noqa: BLE001 - recorded per case
                results.append(
                    CaseResult(
                        case_id=f"citerag:{q['id']}",
                        suite=SUITE,
                        group="answerable" if q["answerable"] else "out_of_scope",
                        passed=False,
                        expected="answer or refusal",
                        observed=f"error: {type(exc).__name__}: {exc}",
                        latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                        latency_kind="measured",
                        details={"error": True, "split": q.get("split")},
                    )
                )
                if getattr(exc, "is_budget_stop", False):
                    break
                continue
            llm_ms = round(float(usage.get("latency_s", time.perf_counter() - t0)) * 1000, 1)
            context_uids = [u for p in context for u in p.get("uids", [])]
            corpus_uids = known_corpus_uids | set(context_uids)

            if raw.strip().upper().startswith(CITERAG_NOT_FOUND):
                item = {
                    "refused": True,
                    "reason": "model_not_found",
                    "answer": cr_config.REFUSAL_TEXT,
                    "raw_answer": raw,
                    "citations": {},
                    "timings_ms": {"retrieval": 0.0, "llm": llm_ms},
                    "llm": usage,
                }
            else:
                rep = check(raw, parser, corpus_uids, context_uids)
                if not rep.ok:
                    item = {
                        "refused": True,
                        "reason": "no_valid_citations",
                        "answer": cr_config.REFUSAL_TEXT,
                        "raw_answer": raw,
                        "citations": asdict(rep),
                        "timings_ms": {"retrieval": 0.0, "llm": llm_ms},
                        "llm": usage,
                    }
                else:
                    cleaned = strip_bad_citations(raw, parser, set(rep.valid))
                    item = {
                        "refused": False,
                        "reason": "answered",
                        "answer": cleaned,
                        "raw_answer": raw,
                        "citations": asdict(rep),
                        "timings_ms": {"retrieval": 0.0, "llm": llm_ms},
                        "llm": usage,
                    }

            case = score_item(q, item, neighbors=self.neighbors)
            case.latency_kind = "measured"
            case.cost_usd = round(float(usage.get("cost_usd", 0.0)), 8)
            case.cost_kind = "api"
            results.append(case)
        return results


def refused_before_llm(item: dict[str, Any]) -> bool:
    """True when CiteRAG refused before calling the model (no tokens billed)."""

    return str(item.get("reason", "")) in {
        "low_retrieval_score",
        "reference_not_in_text",
        "question_too_long",
        "empty_question",
    }
