"""Shared fixtures of the suite E tests.

Makes ``citeproof_bench`` importable from ``bench/src`` when the bench distribution is not
installed, and gives access to the repository's synthetic PDF fixture corpus.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

BENCH_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = BENCH_ROOT.parent
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "pdf"

if importlib.util.find_spec("citeproof_bench") is None:  # pragma: no cover - depends on the install
    sys.path.insert(0, str(BENCH_ROOT / "src"))


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    return FIXTURES
