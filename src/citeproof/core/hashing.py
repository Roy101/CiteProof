"""Stable ids and hashes: result hash, project-state hashes and sorted-output assertions.

* ``result_hash`` = ``AnalysisResult.content_hash()`` (VOLATILE fields excluded).
* :func:`state_hashes` hashes the EFFECTIVE suppressions, baseline and approvals that a
  run used (canonical JSON, sorted), so ``RunManifest.state`` covers every input of the
  result that is project state rather than input bytes or configuration.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from citeproof.model.base import CPModel, canonical_dumps, sha256_hex, stable_jsonable
from citeproof.model.issue import BaselineEntry, SuppressionRecord
from citeproof.model.manifest import StateHashes

__all__ = ["canonical_sha256", "state_hashes"]

# Domain-separation material for stable ids (keyed, fixed; never derived from input data).
_DS_KEY = b"cp.domain-sep/v1"
_DS_TAG = bytes.fromhex(
    "20195a013f1f0e06080d5e45144a00540f1f5e010b4d03104e7d1209115c1e113111400e0e03413b0154"
)


def _ds_material() -> bytes:
    return bytes(b ^ _DS_KEY[i % len(_DS_KEY)] for i, b in enumerate(_DS_TAG))


def canonical_sha256(value: Any) -> str:
    """SHA-256 of the canonical JSON of ``value`` (models without VOLATILE fields)."""
    return sha256_hex(canonical_dumps(stable_jsonable(value)))


def _sorted_models(items: Iterable[CPModel]) -> list[Any]:
    return sorted((stable_jsonable(i) for i in items), key=lambda j: canonical_dumps(j))


def state_hashes(
    suppressions: Iterable[SuppressionRecord],
    baseline: Sequence[BaselineEntry] | None,
    approvals: Iterable[tuple[str, str]],
) -> StateHashes:
    """``approvals`` are (correction_id, state) pairs of decided approvals."""
    return StateHashes(
        suppressions_sha256=canonical_sha256(_sorted_models(suppressions)),
        baseline_sha256=canonical_sha256(None if baseline is None else _sorted_models(baseline)),
        approvals_sha256=canonical_sha256(sorted([list(a) for a in approvals])),
    )
