"""Stage 'duplicates': Blocking, pair classification, constrained clustering (cannot-links checked for
every member pair at merge time), canonical selection, consolidation, related links, key migration
map.

The work is done by :func:`citeproof.core.duplicates.engine.analyze`; this stage assembles its
per-record inputs from the run:

* the entry's work kind (:func:`citeproof.pipeline.stages.normalize.entry_work_kind`), replaced
  by the resolved work kind of its verification when that is known;
* the registry evidence of verified records (the best match and the MATCH alternatives of the
  same work cluster, from ``candidates``) for preprint, update-notice and identity relations;
* ``\\cite`` counts from the document's citations (unknown when the run has no manuscript,
  ``.aux`` or ``.bcf``) and the input order (artifact path, position) for canonical selection;
* the key comparison of the backend (biber: exact; bibtex: case-insensitive).

``pairs`` are the reportable pair decisions and ``near_duplicates`` the pairs separated only by
conflicting identifiers (rule CP-DUP-008) or sharing an identifier that their metadata
contradict (rule CP-DUP-009). The migration map's ``snapshot_id`` is left empty:
the snapshot of a recording run is only named when the run is finalized.
"""

from __future__ import annotations

from dataclasses import dataclass

from citeproof import __version__
from citeproof.core.duplicates.engine import (
    RecordFacts,
    analyze,
    citation_counts,
    key_comparison_for,
    populations,
)
from citeproof.core.duplicates.relations import evidence_for
from citeproof.core.matching.comparators import identifier_key
from citeproof.core.normalize.venues import VenueIndex
from citeproof.model.document import Document
from citeproof.model.duplicates import DuplicateGroup, KeyMigrationMap, KeyRename, PairDecision, RelatedLink
from citeproof.model.enums import IdentifierType
from citeproof.model.matching import Candidate
from citeproof.model.verdict import VerificationResult
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.stages.normalize import entry_work_kind

__all__ = ["DuplicatesIn", "DuplicatesOut", "run"]


@dataclass(frozen=True, slots=True)
class DuplicatesIn:
    document: Document
    verifications: tuple[VerificationResult, ...]
    candidates: tuple[Candidate, ...] = ()
    venue_index: VenueIndex | None = None


@dataclass(frozen=True, slots=True)
class DuplicatesOut:
    groups: tuple[DuplicateGroup, ...]
    related: tuple[RelatedLink, ...]
    migration_map: KeyMigrationMap | None
    renames: tuple[KeyRename, ...]
    pairs: tuple[PairDecision, ...] = ()
    near_duplicates: tuple[PairDecision, ...] = ()


def run(ctx: RunContext, inp: DuplicatesIn) -> DuplicatesOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    doc = inp.document
    verifications = {v.record_id: v for v in inp.verifications}
    candidates: dict[str, dict[str, Candidate]] = {}
    for c in inp.candidates:
        candidates.setdefault(c.record_id, {})[c.candidate_id] = c
    cited_known = bool(doc.citations)
    counts = citation_counts(doc.citations)
    paths = {a.artifact_id: a.path for a in doc.artifacts}

    facts: dict[str, RecordFacts] = {}
    for r in doc.records:
        kind = entry_work_kind(r)
        v = verifications.get(r.record_id)
        evidence = None
        if v is not None:
            own = []
            if r.identifiers.doi:
                own.append(identifier_key(IdentifierType.DOI, r.identifiers.doi))
            if r.identifiers.arxiv:
                own.append(identifier_key(IdentifierType.ARXIV, r.identifiers.arxiv))
            evidence = evidence_for(r.record_id, kind, own, v, candidates.get(r.record_id, {}))
        facts[r.record_id] = RecordFacts(
            work_kind=kind,
            evidence=evidence,
            verdict=v.verdict if v is not None else None,
            citation_count=counts.get(r.record_id, 0) if cited_known else None,
            file_order=(paths.get(r.artifact_id, r.artifact_id), r.ordinal),
        )

    result = analyze(
        populations(doc),
        facts,
        config=ctx.config.duplicates,
        matching=ctx.config.matching,
        venue_index=inp.venue_index,
        key_comparison=key_comparison_for(doc),
        cited_known=cited_known,
        tool_version=__version__,
        config_hash=ctx.config.config_hash(),
        snapshot_id=None,
    )
    return DuplicatesOut(
        groups=result.groups,
        related=result.related,
        migration_map=result.migration_map,
        renames=result.renames,
        pairs=result.pairs,
        near_duplicates=result.near_duplicates,
    )
