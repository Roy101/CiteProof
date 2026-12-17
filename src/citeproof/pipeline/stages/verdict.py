"""Stage 'verdict': Signals + coverage + relevance table -> VerificationResults (core.verdict).

For every entry the stage applies :func:`citeproof.core.verdict.policy.decide` to its
resolution, its candidates, every provider call made for it (refused calls and retraction
lookups included), doi.org/ra's answers for its DOI readings and the evidence of those calls.
The year of the run's ``as_of_date`` is the only notion of "today".

:func:`provider_unavailable_findings` turns the coverage rows into the
``engine.provider_unavailable`` stage findings behind CP-ENG-007.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from citeproof.core.matching.comparators import entry_view
from citeproof.core.matching.resolver import Resolution
from citeproof.core.normalize.venues import VenueIndex
from citeproof.core.verdict.policy import VerdictInputs, decide
from citeproof.core.verdict.signals import RaReading
from citeproof.model.document import Document
from citeproof.model.enums import Outcome, ProviderRole, UnavailableReason, WorkKind
from citeproof.model.evidence import Evidence
from citeproof.model.matching import Candidate, MatchResult
from citeproof.model.provider import NO_EVIDENCE_REASONS, LookupResult
from citeproof.model.rules_context import SubFinding
from citeproof.model.verdict import VerificationResult
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.stages.normalize import entry_work_kind

__all__ = ["EntryCalls", "VerdictIn", "VerdictOut", "run"]


@dataclass(frozen=True, slots=True)
class EntryCalls:
    """The calls recorded for one entry (from the retrieve stage)."""

    lookups: tuple[LookupResult, ...] = ()
    ra: tuple[RaReading, ...] = ()
    work_kind: WorkKind | None = None


@dataclass(frozen=True, slots=True)
class VerdictIn:
    document: Document
    matches: tuple[MatchResult, ...]
    lookups: tuple[LookupResult, ...]
    resolutions: tuple[Resolution, ...] = ()
    candidates: tuple[Candidate, ...] = ()
    calls: Mapping[str, EntryCalls] = field(default_factory=dict)
    evidence: Mapping[str, Evidence] = field(default_factory=dict)
    roles: Mapping[str, ProviderRole] = field(default_factory=dict)
    venue_index: VenueIndex | None = None


@dataclass(frozen=True, slots=True)
class VerdictOut:
    verifications: tuple[VerificationResult, ...]


def run(ctx: RunContext, inp: VerdictIn) -> VerdictOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    resolutions = {r.record_id: r for r in inp.resolutions}
    by_record: dict[str, list[Candidate]] = {}
    for c in inp.candidates:
        by_record.setdefault(c.record_id, []).append(c)
    as_of_year = int(ctx.as_of_date[:4])
    out: list[VerificationResult] = []
    for record in sorted(inp.document.records, key=lambda r: (r.artifact_id, r.ordinal)):
        resolution = resolutions.get(record.record_id)
        if resolution is None:
            raise ValueError(f"no resolution for record {record.record_id}")
        calls = inp.calls.get(record.record_id, EntryCalls())
        kind = calls.work_kind or entry_work_kind(record)
        out.append(
            decide(
                VerdictInputs(
                    record=record,
                    work_kind=kind,
                    resolution=resolution,
                    candidates=tuple(by_record.get(record.record_id, ())),
                    lookups=calls.lookups,
                    ra=calls.ra,
                    evidence=inp.evidence,
                    as_of_year=as_of_year,
                    roles=inp.roles,
                    entry=entry_view(record, kind),
                    venue_index=inp.venue_index,
                ),
                matching=ctx.config.matching,
                verdict=ctx.config.verdict,
                relevance=ctx.relevance,
            )
        )
    return VerdictOut(verifications=tuple(out))


#: Reasons that do not mean an enabled provider failed: the provider is switched off, it
#: cannot answer this kind of query at all, or the privacy settings did not permit the query
#: (the reasons decided before anything is attempted).
_NOT_A_FAILURE: frozenset[UnavailableReason] = NO_EVIDENCE_REASONS


def provider_unavailable_findings(
    verifications: tuple[VerificationResult, ...],
) -> dict[str, tuple[SubFinding, ...]]:
    """``engine.provider_unavailable`` findings: one per provider that was unavailable for at
    least one entry, for a reason other than being disabled, unsupported or privacy-blocked.

    The discriminator is the provider name. ``detail`` names the provider, how many of the
    entries it was consulted for were affected, and the sorted reasons.
    """
    consulted: dict[str, int] = {}
    affected: dict[str, int] = {}
    reasons: dict[str, set[str]] = {}
    for v in verifications:
        for row in v.coverage:
            if row.unavailable_reason in _NOT_A_FAILURE:
                continue
            consulted[row.provider] = consulted.get(row.provider, 0) + 1
            if row.outcome is Outcome.UNAVAILABLE and row.unavailable_reason is not None:
                affected[row.provider] = affected.get(row.provider, 0) + 1
                reasons.setdefault(row.provider, set()).add(row.unavailable_reason.value)
    findings = tuple(
        SubFinding(
            discriminator=provider,
            message_args={
                "detail": f"{provider} for {affected[provider]} of {consulted[provider]} entries "
                f"({', '.join(sorted(reasons[provider]))})"
            },
        )
        for provider in sorted(affected)
    )
    return {"engine.provider_unavailable": findings} if findings else {}
