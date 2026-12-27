"""Stage 'corrections': Plan field diffs from rule correction policies and duplicate consolidations;
apply stored approvals (keyed by content identity); report orphaned approvals.

The planning itself is :func:`citeproof.core.corrections.planner.plan_corrections`; this stage
assembles its inputs from the run:

* the provider records of each verified entry's adopted work cluster (the candidates that share
  the best match's ``work_cluster_id``), for the conflict check of autofix and the fill gates,
  and how each of them was retrieved (:func:`cluster_retrievals`);
* the ``.bib`` key-reference fields (``crossref``, ``xdata``, ...) that name a migrated key
  (:func:`citeproof.core.duplicates.migration.internal_references`), each tied to the rule of
  its duplicate class (CP-DUP-001 confirmed, CP-DUP-002 probable);
* whether each input file is pure ASCII (LaTeX encoding of adopted values).

``issues`` in the output are the input issues with ``fix`` set to their planned correction;
``stage_findings`` carries ``engine.approval_orphaned`` (CP-ENG-003). Rules run before this
stage, so the orchestrator evaluates the engine rules again when an approval is orphaned.

:func:`apply_corrections` writes the corrections a user accepted into the original ``.bib``
bytes through the span writer (:mod:`citeproof.formats.bibtex.writer`): every byte outside the
edited spans is copied unchanged, and a correction whose ``before`` value no longer matches
the file (for instance because another accepted correction changed the same value) is
skipped and reported, never forced.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Final

from citeproof.core.corrections.planner import KeyReference, plan_corrections, select_applicable
from citeproof.core.duplicates.migration import internal_references
from citeproof.formats.bibtex.reader import read_bib
from citeproof.formats.bibtex.writer import (
    DuplicateFieldError,
    StaleEditError,
    apply_edits,
    edits_for_diff,
)
from citeproof.model.correction import Correction
from citeproof.model.duplicates import DuplicateGroup, KeyMigrationMap, KeyRename, normalize_key
from citeproof.model.enums import DuplicateClass, RetrievalMode
from citeproof.model.issue import Issue
from citeproof.model.matching import Candidate
from citeproof.model.provider import ProviderRecord
from citeproof.model.record import BibRecord
from citeproof.model.rules import Rule
from citeproof.model.rules_context import SubFinding
from citeproof.model.suggestion import ReviewRequired
from citeproof.model.verdict import VerificationResult
from citeproof.pipeline.context import RunContext

__all__ = [
    "AppliedCorrections",
    "CorrectionsIn",
    "CorrectionsOut",
    "adopted_records",
    "apply_corrections",
    "cluster_retrievals",
    "key_references",
    "run",
]

_GROUP_RULE: Final = {DuplicateClass.CONFIRMED: "CP-DUP-001", DuplicateClass.PROBABLE: "CP-DUP-002"}
_KEY_SPLIT: Final = re.compile(r"\s*,\s*")


@dataclass(frozen=True, slots=True)
class CorrectionsIn:
    issues: tuple[Issue, ...]
    groups: tuple[DuplicateGroup, ...]
    approvals: dict[str, str]  # correction_id -> state
    records: tuple[BibRecord, ...] = ()
    verifications: tuple[VerificationResult, ...] = ()
    candidates: tuple[Candidate, ...] = ()
    rules: tuple[Rule, ...] = ()
    migration_map: KeyMigrationMap | None = None
    key_renames: tuple[KeyRename, ...] = ()
    ascii_artifacts: dict[str, bool] | None = None  # artifact_id -> the file's bytes are ASCII


@dataclass(frozen=True, slots=True)
class CorrectionsOut:
    corrections: tuple[Correction, ...]
    orphaned_approvals: tuple[str, ...]
    issues: tuple[Issue, ...] = ()
    review_required: tuple[ReviewRequired, ...] = ()
    stage_findings: dict[str, tuple[SubFinding, ...]] = field(default_factory=dict)


def adopted_records(
    verifications: Iterable[VerificationResult], candidates: Iterable[Candidate]
) -> dict[str, tuple[ProviderRecord, ...]]:
    """Per verified record, the provider records of its best match's work cluster (sorted by
    candidate id)."""
    clusters = {v.record_id: v.best_match.work_cluster_id for v in verifications if v.best_match is not None}
    members: dict[str, list[Candidate]] = {}
    for c in candidates:
        if clusters.get(c.record_id) == c.work_cluster_id:
            members.setdefault(c.record_id, []).append(c)
    return {
        rid: tuple(c.provider_record for c in sorted(cs, key=lambda c: c.candidate_id))
        for rid, cs in sorted(members.items())
    }


def cluster_retrievals(
    verifications: Iterable[VerificationResult], candidates: Iterable[Candidate]
) -> dict[str, dict[str, RetrievalMode]]:
    """Per verified record, how each provider record of its best match's work cluster was
    retrieved, keyed by the record's evidence id. A record retrieved both by an identifier
    lookup and otherwise counts as an identifier lookup."""
    clusters = {v.record_id: v.best_match.work_cluster_id for v in verifications if v.best_match is not None}
    out: dict[str, dict[str, RetrievalMode]] = {}
    for c in sorted(candidates, key=lambda c: c.candidate_id):
        if clusters.get(c.record_id) != c.work_cluster_id:
            continue
        seen = out.setdefault(c.record_id, {})
        eid = c.provider_record.evidence.evidence_id
        if seen.get(eid) is not RetrievalMode.IDENTIFIER_LOOKUP:
            seen[eid] = c.retrieval
    return {rid: dict(sorted(m.items())) for rid, m in sorted(out.items())}


def key_references(
    records: Sequence[BibRecord], migration_map: KeyMigrationMap | None
) -> tuple[KeyReference, ...]:
    """The key-reference rewrites of ``migration_map`` with the rule of their duplicate class
    (CP-DUP-001 when a confirmed migration is involved, else CP-DUP-002)."""
    if migration_map is None:
        return ()
    mode = migration_map.key_comparison
    cls = {normalize_key(m.from_key, mode): m.cls for m in migration_map.migrations}
    out: list[KeyReference] = []
    for ref in internal_references(records, migration_map):
        involved = {
            cls[k] for t in _KEY_SPLIT.split(ref.before) if (k := normalize_key(t.strip(), mode)) in cls
        }
        confirmed = DuplicateClass.CONFIRMED in involved
        rule = _GROUP_RULE[DuplicateClass.CONFIRMED if confirmed else DuplicateClass.PROBABLE]
        out.append(KeyReference(record_id=ref.record_id, field=ref.field, after=ref.after, rule_id=rule))
    return tuple(out)


def run(ctx: RunContext, inp: CorrectionsIn) -> CorrectionsOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    plan = plan_corrections(
        records=inp.records,
        issues=inp.issues,
        groups=inp.groups,
        verifications=inp.verifications,
        rules=inp.rules,
        approvals=inp.approvals,
        adopted=adopted_records(inp.verifications, inp.candidates),
        key_references=key_references(inp.records, inp.migration_map),
        key_renames=inp.key_renames,
        ascii_artifacts=inp.ascii_artifacts,
        retrievals=cluster_retrievals(inp.verifications, inp.candidates),
    )
    return CorrectionsOut(
        corrections=plan.corrections,
        orphaned_approvals=plan.orphaned_approvals,
        issues=plan.issues,
        review_required=plan.review_required,
        stage_findings=plan.stage_findings,
    )


@dataclass(frozen=True, slots=True)
class AppliedCorrections:
    """The corrected bytes, the corrections written, and the ones skipped with the reason
    (``stale``: the file no longer has the ``before`` value or the entry, for instance because
    an earlier correction changed it; ``duplicate_field``: the entry holds the field twice;
    ``invalid``: the value cannot be written; ``other_file``: a diff targets another file)."""

    data: bytes
    applied: tuple[str, ...]
    skipped: tuple[tuple[str, str], ...]


def apply_corrections(
    data: bytes,
    corrections: Iterable[Correction],
    *,
    artifact_id: str,
    path: str | None = None,
    approve_autofix: bool = False,
    accept_safe: bool = False,
) -> AppliedCorrections:
    """Write the accepted corrections (approved ones; with ``approve_autofix``, autofix ones;
    with ``accept_safe``, safe ones) whose target records belong to the artifact
    ``artifact_id`` (the ``.bib`` file ``data``) into ``data``, one diff at a time.

    The file is read again after every applied diff, so later diffs see the current spans
    (several fields added to one entry stay well formed) and a later diff whose ``before`` no
    longer matches (an earlier correction changed the same value) is refused as ``stale``. A
    correction is applied whole or not at all."""
    current = data
    applied: list[str] = []
    skipped: list[tuple[str, str]] = []
    prefix = artifact_id[:16] + ":"
    for c in select_applicable(corrections, approve_autofix=approve_autofix, accept_safe=accept_safe):
        inside = [d.effective_target.startswith(prefix) for d in c.diffs]
        if not any(inside):
            continue  # a correction for another file
        if not all(inside):
            skipped.append((c.correction_id, "other_file"))
            continue
        tentative = current
        reason: str | None = None
        for d in c.diffs:
            read = read_bib(tentative, artifact_id=artifact_id, path=path)
            target = next((r for r in read.records if r.record_id == d.effective_target), None)
            if target is None:
                reason = "stale"
                break
            try:
                tentative = apply_edits(tentative, edits_for_diff(tentative, target, d, read.encoding))
            except StaleEditError:
                reason = "stale"
            except DuplicateFieldError:
                reason = "duplicate_field"
            except ValueError:
                reason = "invalid"
            if reason is not None:
                break
        if reason is not None:
            skipped.append((c.correction_id, reason))
            continue
        current = tentative
        applied.append(c.correction_id)
    return AppliedCorrections(data=current, applied=tuple(applied), skipped=tuple(skipped))
