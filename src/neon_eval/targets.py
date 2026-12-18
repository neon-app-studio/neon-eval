"""Locate the public target repositories and import their packages.

Only the public ``neon-sentinel`` and ``citerag`` checkouts are accepted. Any
path that names a private or sealed dataset is refused before it is read.
"""

from __future__ import annotations

import importlib
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

_FORBIDDEN_MARKERS = ("sealed", "archive")


class TargetError(RuntimeError):
    """The target repository is missing, refused, or cannot be imported."""


def refuse_private(path: Path) -> None:
    for part in Path(path).resolve().parts:
        lowered = part.lower()
        if any(marker in lowered for marker in _FORBIDDEN_MARKERS):
            raise TargetError(f"refusing path {path}: only public target repositories are allowed")


def _candidates(name: str, env: str, explicit: str | Path | None) -> list[Path]:
    if explicit:
        return [Path(explicit)]
    if os.environ.get(env):
        return [Path(os.environ[env])]
    here = Path.cwd()
    out: list[Path] = []
    for base in [here, *here.parents]:
        out.append(base / "refs" / name)
        out.append(base / name)
    return out


def find_repo(name: str, marker: str, env: str, explicit: str | Path | None = None) -> Path:
    for candidate in _candidates(name, env, explicit):
        refuse_private(candidate)
        if (candidate / marker).exists():
            return candidate.resolve()
    raise TargetError(
        f"public {name} checkout not found; pass --{name}-repo or set {env}"
    )


def find_sentinel_repo(explicit: str | Path | None = None) -> Path:
    return find_repo("neon-sentinel", "sentinel/__init__.py", "NEON_EVAL_SENTINEL_REPO", explicit)


def find_citerag_repo(explicit: str | Path | None = None) -> Path:
    return find_repo("citerag", "eval/questions.jsonl", "NEON_EVAL_CITERAG_REPO", explicit)


def import_from(repo: Path, package: str, subpackage_dir: str = "") -> ModuleType:
    """Import ``package`` from ``repo`` (optionally ``repo/subpackage_dir``)."""

    refuse_private(repo)
    root = str((repo / subpackage_dir).resolve())
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        module = importlib.import_module(package)
    except ImportError as exc:
        raise TargetError(f"cannot import {package} from {repo}: {exc}") from exc
    origin = Path(getattr(module, "__file__", "") or "").resolve()
    if repo.resolve() not in origin.parents:
        raise TargetError(f"{package} was imported from {origin}, not from {repo}")
    return module


def git_commit(repo: Path) -> str:
    head = repo / ".git" / "HEAD"
    try:
        text = head.read_text(encoding="utf-8").strip()
        if text.startswith("ref:"):
            ref = text.split(" ", 1)[1].strip()
            ref_path = repo / ".git" / ref
            if ref_path.is_file():
                return ref_path.read_text(encoding="utf-8").strip()[:12]
            packed = repo / ".git" / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8").splitlines():
                    if line.endswith(" " + ref):
                        return line.split(" ", 1)[0][:12]
            return "unknown"
        return text[:12]
    except OSError:
        return "unknown"


@contextmanager
def chdir(path: Path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)
