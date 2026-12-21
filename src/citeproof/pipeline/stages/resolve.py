"""Stage 'resolve': Identity resolution: comparators, constraints, fixed-weight scoring, work clusters,
thresholds, abstention -> MatchResults.

Each entry is resolved against its own candidates (:func:`citeproof.core.matching.resolver.
resolve`) with the identifier states its identifier phase established (an unregistered DOI is
``absent``, a DOI registered at an agency without a 1.0 registry is ``unvalidated``). The
:class:`~citeproof.core.matching.resolver.Resolution` objects are passed on to the verdict stage;
``matches`` lists every candidate's :class:`~citeproof.model.matching.MatchResult`, records in
document order and candidates in the resolver's ``(-total_weight, candidate_id)`` order.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from citeproof.core.matching.comparators import entry_view
from citeproof.core.matching.constraints import IdentifierState
from citeproof.core.matching.resolver import Resolution, resolve
from citeproof.core.normalize.venues import VenueIndex
from citeproof.model.document import Document
from citeproof.model.enums import RecordSourceFormat, WorkKind
from citeproof.model.matching import Candidate, MatchResult
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.stages.normalize import entry_work_kind

__all__ = ["ResolveIn", "ResolveOut", "run"]


@dataclass(frozen=True, slots=True)
class ResolveIn:
    document: Document
    candidates: tuple[Candidate, ...]
    identifier_states: Mapping[str, tuple[tuple[str, IdentifierState], ...]] = field(default_factory=dict)
    work_kinds: Mapping[str, WorkKind] = field(default_factory=dict)
    venue_index: VenueIndex | None = None


@dataclass(frozen=True, slots=True)
class ResolveOut:
    matches: tuple[MatchResult, ...]
    resolutions: tuple[Resolution, ...] = ()


def run(ctx: RunContext, inp: ResolveIn) -> ResolveOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    by_record: dict[str, list[Candidate]] = {}
    for c in inp.candidates:
        by_record.setdefault(c.record_id, []).append(c)
    resolutions: list[Resolution] = []
    for record in sorted(inp.document.records, key=lambda r: (r.artifact_id, r.ordinal)):
        kind = inp.work_kinds.get(record.record_id) or entry_work_kind(record)
        resolutions.append(
            resolve(
                entry_view(record, kind),
                record.record_id,
                by_record.get(record.record_id, ()),
                ctx.config.matching,
                identifier_states=dict(inp.identifier_states.get(record.record_id, ())),
                venue_index=inp.venue_index,
                swapped_names=record.source_format is RecordSourceFormat.TEXT_REFERENCE,
            )
        )
    matches = tuple(m for r in resolutions for m in r.matches)
    return ResolveOut(matches=matches, resolutions=tuple(resolutions))
