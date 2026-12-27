"""The safe set of a run: what "Accept all safe fixes" approves (VERIFICATION_PROTOCOL.md 14.7).

The planner marks each correction ``safe`` (:mod:`citeproof.core.corrections.planner`). The
safe set of a run, given the decisions stored in its project, is every safe correction that is
not rejected. Its :attr:`SafeSet.digest` is the SHA-256 of the sorted correction ids: the web
confirmation page and ``GET /runs/{rid}/corrections/safe`` show a set and its digest, and the
accepting request must carry the same digest, so that exactly the set a person saw is approved
(a decision taken in between, or a new run, changes it). Correction ids are content hashes of
the proposed values, so the digest also covers the values.

Pure and deterministic.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.correction import Correction
from citeproof.model.enums import ApprovalState, CorrectionKind

__all__ = ["SAFE_SET_VERSION", "SafeSet", "safe_digest", "safe_set"]

#: Version of the digest payload.
SAFE_SET_VERSION: Final = 1


def safe_digest(correction_ids: Iterable[str]) -> str:
    """SHA-256 of the canonical JSON of the sorted, distinct ``correction_ids``."""
    return sha256_hex(canonical_dumps({"v": SAFE_SET_VERSION, "ids": sorted(set(correction_ids))}))


@dataclass(frozen=True, slots=True)
class SafeSet:
    """The safe corrections of a run that are not rejected.

    ``pending`` are the ones still waiting for a decision (approving the set approves them);
    ``approved`` are already approved. ``rows`` count the pending ones per ``(kind, field)``.
    """

    corrections: tuple[Correction, ...]
    pending: tuple[Correction, ...]
    approved: tuple[Correction, ...]

    @property
    def correction_ids(self) -> tuple[str, ...]:
        return tuple(c.correction_id for c in self.corrections)

    @property
    def digest(self) -> str:
        return safe_digest(self.correction_ids)

    @property
    def count(self) -> int:
        return len(self.pending)

    @property
    def by_kind(self) -> dict[str, int]:
        out = {k.value: 0 for k in CorrectionKind}
        for c in self.pending:
            out[c.kind.value] += 1
        return out

    @property
    def rows(self) -> tuple[tuple[str, str, int], ...]:
        """``(kind, field, count)`` of the pending corrections, sorted. A correction counts
        once for each field it changes."""
        counts: dict[tuple[str, str], int] = {}
        for c in self.pending:
            for name in sorted({d.field for d in c.diffs}):
                key = (c.kind.value, name)
                counts[key] = counts.get(key, 0) + 1
        return tuple((kind, name, n) for (kind, name), n in sorted(counts.items()))

    @property
    def by_field(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for _, name, n in self.rows:
            out[name] = out.get(name, 0) + n
        return dict(sorted(out.items()))


def safe_set(corrections: Iterable[Correction], decisions: Mapping[str, ApprovalState]) -> SafeSet:
    """The safe set of ``corrections`` under the stored ``decisions`` (correction id to state;
    a correction without a stored decision has the state its run recorded)."""
    chosen: list[Correction] = []
    pending: list[Correction] = []
    approved: list[Correction] = []
    for c in sorted(corrections, key=lambda c: c.correction_id):
        if not c.safe:
            continue
        state = decisions.get(c.correction_id, c.state)
        if state is ApprovalState.PROPOSED:
            pending.append(c)
        elif state is ApprovalState.APPROVED:
            approved.append(c)
        else:
            continue
        chosen.append(c)
    return SafeSet(corrections=tuple(chosen), pending=tuple(pending), approved=tuple(approved))
