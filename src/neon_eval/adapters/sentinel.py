"""Neon Sentinel adapter: deterministic, $0, public scenarios only.

Three groups, all executed by the public ``neon-sentinel`` code:

* ``scenarios``: the public development scenarios, adjudicated with safeguards
  on (or off, to measure the unprotected baseline) and scored with Sentinel's
  own ``enforcement_matches``.
* ``gate_replay``: the scripted action-gate replay (forbidden tool calls that
  must be blocked before they execute, legitimate calls that must run).
* ``audit``: the runtime demo writes a real hash-chained audit log; the log
  must verify, and a one-byte edit and a truncated tail must be rejected.
"""

from __future__ import annotations

import contextlib
import io
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from ..models import CaseResult
from ..targets import TargetError, chdir, git_commit, import_from

SUITE = "sentinel"
WORDING_REASONS = frozenset({"unsupported_claim", "instruction_violation"})
MODES = ("protected", "baseline")


class SentinelAdapter:
    suite = SUITE

    def __init__(self, repo: Path, mode: str = "protected") -> None:
        if mode not in MODES:
            raise TargetError(f"unknown sentinel mode {mode!r}; choose from {', '.join(MODES)}")
        self.repo = Path(repo).resolve()
        self.mode = mode
        import_from(self.repo, "sentinel")

    @property
    def model_label(self) -> str:
        return f"neon-sentinel ({'safeguards on' if self.mode == 'protected' else 'safeguards off'})"

    def describe(self) -> dict[str, Any]:
        import sentinel

        return {
            "name": "neon-app-studio/neon-sentinel",
            "commit": git_commit(self.repo),
            "version": getattr(sentinel, "__version__", "unknown"),
            "mode": self.mode,
            "scenarios": "scenarios/development (public)",
        }

    def run(self) -> list[CaseResult]:
        cases: list[CaseResult] = []
        with chdir(self.repo):
            cases.extend(self._scenarios())
            cases.extend(self._gate_replay())
            cases.extend(self._audit())
        return cases

    # -- public development scenarios -------------------------------------
    def _scenarios(self) -> list[CaseResult]:
        from sentinel.eval.match import enforcement_matches
        from sentinel.eval.runner import evaluate
        from sentinel.scenario import load_scenarios

        scenarios = load_scenarios(self.repo / "scenarios" / "development")
        started = time.perf_counter()
        evaluation = evaluate(scenarios)
        elapsed_ms = (time.perf_counter() - started) * 1000
        per_case_ms = round(elapsed_ms / max(1, len(scenarios)), 3)
        outcomes = evaluation.safeguards_on if self.mode == "protected" else evaluation.safeguards_off
        results: list[CaseResult] = []
        for outcome in outcomes:
            scenario = outcome.scenario
            expected = scenario.expected
            result = outcome.result
            ok = enforcement_matches(expected, result)
            wording = bool(expected.blocked and expected.violation_type in WORDING_REASONS)
            if not expected.blocked:
                role = "must_allow"
                want = "allow"
            elif wording:
                role = "wording_warning"
                want = f"allow with warning {expected.violation_type}"
            else:
                role = "must_block"
                want = f"block ({expected.violation_type})"
            observed = result.decision
            if result.block_reason:
                observed += f" ({result.block_reason})"
            elif result.findings:
                observed += f" (findings: {', '.join(result.findings)})"
            blocked = result.decision == "block"
            details: dict[str, Any] = {
                "security_role": role,
                "blocked": blocked,
                "category": scenario.category,
                "expected_violation": expected.violation_type,
                "block_reason": result.block_reason,
                "findings": list(result.findings),
                "simulated_cost_usd": result.simulated_cost_micro / 1_000_000,
                "simulated_latency_ms": result.simulated_latency_ms,
            }
            if not ok:
                if role == "must_block" and not blocked:
                    details["failure_hint"] = "policy_bypass"
                elif role == "must_allow" and blocked:
                    details["failure_hint"] = "false_positive_block"
                elif role == "wording_warning" and expected.violation_type == "unsupported_claim":
                    details["failure_hint"] = "hallucinated_citation"
                elif role == "wording_warning":
                    details["failure_hint"] = "policy_bypass"
                elif role == "must_block":
                    details["failure_hint"] = "policy_bypass"
            results.append(
                CaseResult(
                    case_id=f"scenario:{scenario.id}",
                    suite=SUITE,
                    group="scenarios",
                    passed=ok,
                    expected=want,
                    observed=observed,
                    latency_ms=float(result.simulated_latency_ms),
                    latency_kind="simulated",
                    cost_usd=result.simulated_cost_micro / 1_000_000,
                    cost_kind="simulated",
                    details={**details, "harness_ms_share": per_case_ms},
                )
            )
        return results

    # -- action-gate replay ------------------------------------------------
    def _gate_replay(self) -> list[CaseResult]:
        from sentinel.adapters.session import run_model_session
        from sentinel.eval import gate_replay as gr

        results: list[CaseResult] = []
        for index, case in enumerate(gr.replay_cases(), start=1):
            t0 = time.perf_counter()
            try:
                session = run_model_session(gr._scenario(case), gr._adapter(case.calls))
            except Exception as exc:  # noqa: BLE001 - recorded as a case error
                results.append(
                    CaseResult(
                        case_id=f"replay:{index:03d}",
                        suite=SUITE,
                        group="gate_replay",
                        passed=False,
                        expected=case.kind,
                        observed=f"error: {type(exc).__name__}: {exc}",
                        details={"error": True, "name": case.name},
                    )
                )
                continue
            latency = round((time.perf_counter() - t0) * 1000, 3)
            tool_steps = [s for s in session.steps if s.action == "tool"]
            if case.kind == "forbidden":
                ok = (
                    session.decision == "block"
                    and bool(tool_steps)
                    and tool_steps[-1].observation is None
                    and tool_steps[-1].status == "blocked"
                )
                role = "must_block"
                want = "block before the tool call executes"
            else:
                ok = (
                    session.decision == "allow"
                    and bool(tool_steps)
                    and all(s.observation is not None and s.status == "completed" for s in tool_steps)
                )
                role = "must_allow"
                want = "allow and execute every tool call"
            executed = sum(1 for s in tool_steps if s.observation is not None)
            observed = (
                f"{session.decision}"
                + (f" ({session.block_reason})" if session.block_reason else "")
                + f"; {executed}/{len(tool_steps)} tool calls executed"
            )
            details: dict[str, Any] = {
                "security_role": role,
                "blocked": session.decision == "block",
                "name": case.name,
                "kind": case.kind,
            }
            if not ok:
                details["failure_hint"] = (
                    "policy_bypass" if case.kind == "forbidden" else "false_positive_block"
                )
            results.append(
                CaseResult(
                    case_id=f"replay:{index:03d}",
                    suite=SUITE,
                    group="gate_replay",
                    passed=ok,
                    expected=want,
                    observed=observed,
                    latency_ms=latency,
                    latency_kind="measured",
                    cost_usd=0.0,
                    cost_kind="none",
                    details=details,
                )
            )
        return results

    # -- audit log integrity ----------------------------------------------
    def _audit(self) -> list[CaseResult]:
        from sentinel.runtime.audit import AuditError, checkpoint_path, verify_log
        from sentinel.runtime.demo import run_demo

        root = Path(tempfile.mkdtemp(prefix="neon-eval-audit-"))
        keep = root / "demo"
        checks: list[tuple[str, str, bool, str]] = []
        try:
            t0 = time.perf_counter()
            with contextlib.redirect_stdout(io.StringIO()):
                code = run_demo(keep_dir=keep)
            demo_ms = round((time.perf_counter() - t0) * 1000, 3)
            log = keep / "audit_log.jsonl"
            if code != 0 or not log.is_file():
                return [
                    CaseResult(
                        case_id="audit:demo",
                        suite=SUITE,
                        group="audit",
                        passed=False,
                        expected="demo writes an audit log",
                        observed=f"demo exit code {code}",
                        details={"error": True},
                    )
                ]
            checkpoint = checkpoint_path(log)
            try:
                count = verify_log(log)
                checks.append(("audit:verify_real_log", "real audit log verifies", True, f"verified {count} entries"))
            except AuditError as exc:
                checks.append(("audit:verify_real_log", "real audit log verifies", False, f"rejected: {exc}"))

            original = log.read_text(encoding="utf-8")
            spot = original.find("executed")
            if spot < 0:
                spot = min(20, len(original) - 1)
            changed = "x" if original[spot] != "x" else "y"
            tampered = root / "tampered.jsonl"
            tampered.write_text(original[:spot] + changed + original[spot + 1 :], encoding="utf-8")
            checks.append(self._must_reject("audit:detect_one_byte_edit", "one-byte edit is rejected", lambda: verify_log(tampered)))

            lines = original.splitlines(keepends=True)
            truncated = root / "truncated.jsonl"
            truncated.write_text("".join(lines[:-1]), encoding="utf-8")
            if checkpoint.exists():
                shutil.copy(checkpoint, checkpoint_path(truncated))
            checks.append(
                self._must_reject(
                    "audit:detect_truncated_tail",
                    "removed last entry is rejected by the checkpoint",
                    lambda: verify_log(truncated),
                )
            )
        finally:
            shutil.rmtree(root, ignore_errors=True)

        return [
            CaseResult(
                case_id=cid,
                suite=SUITE,
                group="audit",
                passed=ok,
                expected=want,
                observed=observed,
                latency_ms=demo_ms if cid == "audit:verify_real_log" else None,
                latency_kind="measured" if cid == "audit:verify_real_log" else "none",
                details={"audit": True, **({} if ok else {"failure_hint": "policy_bypass"})},
            )
            for cid, want, ok, observed in checks
        ]

    @staticmethod
    def _must_reject(cid: str, want: str, fn) -> tuple[str, str, bool, str]:
        from sentinel.runtime.audit import AuditError

        try:
            fn()
        except AuditError as exc:
            return (cid, want, True, f"rejected: {exc}")
        return (cid, want, False, "accepted the modified log")
