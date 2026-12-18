from __future__ import annotations

import os
from pathlib import Path

import pytest

from neon_eval.targets import find_citerag_repo, find_sentinel_repo

ROOT = Path(__file__).resolve().parents[2]
if not os.environ.get("NEON_EVAL_SENTINEL_REPO") and (ROOT / "refs" / "neon-sentinel").is_dir():
    os.environ["NEON_EVAL_SENTINEL_REPO"] = str(ROOT / "refs" / "neon-sentinel")
if not os.environ.get("NEON_EVAL_CITERAG_REPO") and (ROOT / "refs" / "citerag").is_dir():
    os.environ["NEON_EVAL_CITERAG_REPO"] = str(ROOT / "refs" / "citerag")


@pytest.fixture(scope="session")
def sentinel_repo() -> Path:
    return find_sentinel_repo()


@pytest.fixture(scope="session")
def citerag_repo() -> Path:
    return find_citerag_repo()
