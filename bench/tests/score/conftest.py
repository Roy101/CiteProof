"""Shared helpers of the scoring tests: importability of ``citeproof_bench`` and a factory for
scored references."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

BENCH_ROOT = Path(__file__).resolve().parents[2]

if importlib.util.find_spec("citeproof_bench") is None:  # pragma: no cover - depends on the install
    sys.path.insert(0, str(BENCH_ROOT / "src"))


from citeproof_bench.score.items import ScoredRef  # noqa: E402


def ref(
    *,
    key: str = "k",
    case: str = "R-test-001",
    partition: str | None = None,
    gold_class: str = "genuine_clean",
    suite: str = "G",
    verdict: str | None = "VERIFIED",
    link: set[str] | None = None,
    gold_tokens: set[str] | None = None,
    related: set[str] | None = None,
    track: str = "bib",
    incomplete: bool = False,
    input_doi: str | None = None,
    doi_in_input: bool | None = None,
    title_confidence: str | None = "high",
    best_candidate: str | None = None,
    signals: tuple[dict[str, Any], ...] = (),
    coverage: tuple[dict[str, Any], ...] = (),
    split: str = "test",
    **gold: Any,
) -> ScoredRef:
    g = {"gold_class": gold_class, "suite": suite, **gold}
    return ScoredRef(
        partition_id=partition or f"{case}.{track}",
        case_id=case,
        split=split,
        track=track.split("-")[0],
        track_detail=track,
        key=key,
        gold=g,
        verdict=verdict,
        link=frozenset(link) if link else None,
        gold_tokens=frozenset(gold_tokens or ()),
        related_tokens=frozenset(related or ()),
        record_id=None if verdict is None else f"r-{key}",
        logical_key=f"key:{key}",
        signals=signals,
        coverage=coverage,
        incomplete=incomplete,
        title_confidence=title_confidence,
        best_rule=None,
        retrievals=(),
        snapshot_id="s",
        input_doi=input_doi,
        doi_in_input=doi_in_input,
        best_candidate=best_candidate,
    )


@pytest.fixture
def make_ref() -> Callable[..., ScoredRef]:
    """Factory of :class:`ScoredRef` objects with gold fields as keyword arguments."""
    return ref
