"""Shared fixtures of the corpus tests: the committed pools and corpus of ``bench/data``."""

from __future__ import annotations

import json
import pathlib
from typing import Any

import pytest
from citeproof_bench.pools import PoolWork, load_works

DATA = pathlib.Path(__file__).resolve().parents[2] / "data"
CORPUS = DATA / "corpus"


@pytest.fixture(scope="session")
def data_dir() -> pathlib.Path:
    return DATA


@pytest.fixture(scope="session")
def works() -> list[PoolWork]:
    return load_works(sorted((DATA / "pools" / "genuine").glob("*.jsonl")))


@pytest.fixture(scope="session")
def manifest() -> dict[str, Any]:
    path = CORPUS / "manifest.json"
    if not path.is_file():
        pytest.skip("the corpus has not been built")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data
