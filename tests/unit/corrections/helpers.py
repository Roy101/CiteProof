"""Builders for the correction tests: records read from BibTeX text with the real reader and
normalizer, verification results with registry differences, rule issues and the packaged
rules."""

from __future__ import annotations

import functools
from collections.abc import Mapping, Sequence
from typing import Any

from citeproof.config.models import CiteProofConfig
from citeproof.core.corrections.planner import CorrectionPlan, KeyReference, plan_corrections
from citeproof.core.normalize.records import normalize_records
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.fingerprints import fingerprints
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.correction import FieldDiff
from citeproof.model.duplicates import DuplicateGroup, KeyRename
from citeproof.model.enums import (
    CorrectionMode,
    DiffBasis,
    DiffOp,
    MatchDecision,
    RetrievalMode,
    Severity,
    SuppressionKind,
    Verdict,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.model.issue import Issue, Suppression
from citeproof.model.matching import MatchResult
from citeproof.model.provider import ProviderRecord
from citeproof.model.record import BibRecord
from citeproof.model.rules import Rule
from citeproof.model.verdict import VerificationResult
from citeproof.pipeline.orchestrator import load_run_rules

ARTIFACT = "cd" * 32
CLUSTER = "doi:10.1000/x"


def read(text: str, *, artifact: str = ARTIFACT, path: str = "refs.bib") -> tuple[BibRecord, ...]:
    """``text`` read and normalized like the parse and normalize stages do."""
    result = read_bib(text.encode("utf-8"), artifact_id=artifact, path=path)
    return normalize_records(result.records, [result.bib_file])


def by_key(records: Sequence[BibRecord]) -> dict[str, BibRecord]:
    return {r.key: r for r in records if r.key}


@functools.lru_cache(maxsize=1)
def packaged_rules() -> tuple[Rule, ...]:
    return load_run_rules(CiteProofConfig(), builtin_registry(), ".").rule_set.rules


def rule(rule_id: str) -> Rule:
    return next(r for r in packaged_rules() if r.id == rule_id)


def evidence(provider: str = "crossref", n: int = 1) -> EvidenceRef:
    return EvidenceRef(evidence_id=f"{n:064x}", provider=provider, json_paths=("$.message",))


def registry_diff(
    record: BibRecord,
    field: str,
    after: str | None,
    *,
    op: DiffOp | None = None,
    basis: DiffBasis = DiffBasis.IDENTIFIER_LOOKUP,
    agreeing: tuple[str, ...] = ("crossref",),
    provider: str = "crossref",
    evidence_n: int = 1,
) -> FieldDiff:
    """A difference as the verdict policy reports it: ``before`` is the entry's raw value
    (inherited values included), ``after`` the registry text."""
    fv = record.effective_fields().get(field)
    before = record.entry_type if field == "@type" else (fv.raw if fv is not None else None)
    if op is None:
        op = DiffOp.ADD if before is None else DiffOp.CHANGE
    return FieldDiff(
        record_id=record.record_id,
        logical_key=record.logical_key or "",
        key=record.key,
        field=field,
        op=op,
        before=before if op is not DiffOp.ADD else None,
        after=after,
        basis=basis,
        evidence=(evidence(provider, evidence_n),),
        agreeing_lineages=agreeing,
    )


def match(record: BibRecord, cluster: str = CLUSTER) -> MatchResult:
    return MatchResult(
        record_id=record.record_id,
        candidate_id="crossref:10.1000/x",
        work_cluster_id=cluster,
        comparisons=(),
        constraints=(),
        total_weight=40000,
        upper_threshold=20000,
        lower_threshold=4000,
        decision=MatchDecision.MATCH,
        trace=(),
    )


def verification(
    record: BibRecord, verdict: Verdict, diffs: Sequence[FieldDiff] = (), **extra: Any
) -> VerificationResult:
    best = match(record) if verdict is not Verdict.ID_POINTS_ELSEWHERE else None
    return VerificationResult(
        record_id=record.record_id,
        verdict=verdict,
        policy_version="test",
        best_match=best,
        field_differences=tuple(sorted(diffs, key=lambda d: (d.field, d.op.value, d.after or ""))),
        **extra,
    )


def issue(
    rule_id: str,
    record: BibRecord | None,
    *,
    field: str | None = None,
    expected: str | None = None,
    original: str | None = None,
    discriminator: str = "",
    suppressed: bool = False,
    logical_key: str | None = None,
    evidence_refs: tuple[EvidenceRef, ...] = (),
) -> Issue:
    """An issue of a packaged rule as the engine reports it."""
    r = rule(rule_id)
    fld = field if field is not None else r.field
    lk = logical_key if logical_key is not None else (record.logical_key if record is not None else None)
    return Issue(
        rule_id=r.id,
        rule_version=r.version,
        severity=r.severity if r.severity is not Severity.OFF else Severity.INFO,
        category=r.category,
        message=f"{rule_id} finding",
        logical_key=lk,
        discriminator=discriminator,
        record_id=record.record_id if record is not None else None,
        key=record.key if record is not None else None,
        field=fld,
        original=original,
        expected=expected,
        evidence=evidence_refs,
        correction_policy=r.correction_policy.mode,
        fingerprints=fingerprints(r.id, lk, fld, discriminator, original),
        suppressions=(
            (Suppression(kind=SuppressionKind.EXTERNAL, justification="accepted"),) if suppressed else ()
        ),
    )


def provider_record(**values: Any) -> ProviderRecord:
    fields: dict[str, Any] = {
        "provider": "crossref",
        "provider_record_id": "10.1000/x",
        "evidence": evidence(),
    }
    fields.update(values)
    return ProviderRecord(**fields)


def plan(
    records: Sequence[BibRecord],
    issues: Sequence[Issue] = (),
    *,
    verifications: Sequence[VerificationResult] = (),
    groups: Sequence[DuplicateGroup] = (),
    approvals: Mapping[str, str] | None = None,
    adopted: Mapping[str, Sequence[ProviderRecord]] | None = None,
    key_references: Sequence[KeyReference] = (),
    key_renames: Sequence[KeyRename] = (),
    ascii_artifacts: Mapping[str, bool] | None = None,
    retrievals: Mapping[str, Mapping[str, RetrievalMode]] | None = None,
) -> CorrectionPlan:
    return plan_corrections(
        records=records,
        issues=issues,
        groups=groups,
        verifications=verifications,
        rules=packaged_rules(),
        approvals=approvals,
        adopted=adopted,
        key_references=key_references,
        key_renames=key_renames,
        ascii_artifacts=ascii_artifacts,
        retrievals=retrievals,
    )


def looked_up(
    adopted: Mapping[str, Sequence[ProviderRecord]], mode: RetrievalMode = RetrievalMode.IDENTIFIER_LOOKUP
) -> dict[str, dict[str, RetrievalMode]]:
    """``retrievals`` for ``adopted``: every record retrieved by ``mode``."""
    return {rid: {r.evidence.evidence_id: mode for r in recs} for rid, recs in adopted.items()}


__all__ = [
    "ARTIFACT",
    "CLUSTER",
    "CorrectionMode",
    "by_key",
    "evidence",
    "issue",
    "looked_up",
    "match",
    "packaged_rules",
    "plan",
    "provider_record",
    "read",
    "registry_diff",
    "rule",
    "verification",
]
