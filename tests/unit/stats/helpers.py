"""Builders for the statistics tests: records from BibTeX text (real reader and records stage),
citations, verification results, duplicate groups, related links, issues and applicability rows."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

from citeproof.core.normalize.records import normalize_records
from citeproof.core.normalize.venues import VenueIndex
from citeproof.core.rules.fingerprints import fingerprints
from citeproof.core.stats.compute import Backend, StatsInput, StatsOutput, compute_metrics
from citeproof.core.stats.definitions import parse_metric_definitions
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.base import sha256_hex
from citeproof.model.citation import CitationOccurrence
from citeproof.model.correction import FieldDiff
from citeproof.model.document import InputArtifact, StyleRef
from citeproof.model.duplicates import DuplicateGroup, GroupMember, RelatedLink
from citeproof.model.enums import (
    BaselineState,
    CitationVia,
    DiffBasis,
    DiffOp,
    InputFormat,
    InputRole,
    MatchDecision,
    Outcome,
    Population,
    ProviderRole,
    RelatedKind,
    RenderStatus,
    RetractionStatus,
    RuleCategory,
    Severity,
    StyleKind,
    SuppressionKind,
    UnavailableReason,
    Verdict,
)
from citeproof.model.evidence import EngineInfo, EvidenceRef
from citeproof.model.issue import Issue, Suppression
from citeproof.model.links import RecordLink
from citeproof.model.location import SourceLocation
from citeproof.model.manifest import AnalysisResult
from citeproof.model.matching import MatchResult
from citeproof.model.metrics import MetricDefinition, MetricValue, RuleApplicability
from citeproof.model.person import Person
from citeproof.model.record import BibRecord
from citeproof.model.render import RenderResult
from citeproof.model.verdict import ProviderCoverage, RetractionReport, VerificationResult

ROOT = Path(__file__).resolve().parents[3]
METRICS_DIR = ROOT / "src" / "citeproof" / "data" / "metrics"
BIB_ARTIFACT = sha256_hex(b"stats-test refs.bib")
TEX_ARTIFACT = sha256_hex(b"stats-test paper.tex")
E = Population.ORIGINAL_ENTRIES
U = Population.UNIQUE_PUBLICATIONS


@lru_cache(maxsize=1)
def definitions() -> tuple[MetricDefinition, ...]:
    files = {p.name: p.read_text(encoding="utf-8") for p in sorted(METRICS_DIR.glob("*.yaml"))}
    return parse_metric_definitions(files)


def records(text: str, artifact_id: str = BIB_ARTIFACT, path: str = "refs.bib") -> tuple[BibRecord, ...]:
    read = read_bib(text.encode("utf-8"), artifact_id=artifact_id, path=path)
    return normalize_records(read.records, [read.bib_file])


def by_key(recs: Iterable[BibRecord]) -> dict[str, BibRecord]:
    return {r.key: r for r in recs if r.key is not None}


def artifacts(*, manuscript: bool = True) -> tuple[InputArtifact, ...]:
    items = [
        InputArtifact(
            artifact_id=BIB_ARTIFACT,
            path="refs.bib",
            format=InputFormat.BIBTEX,
            role=InputRole.BIBLIOGRAPHY,
            size=1,
        )
    ]
    if manuscript:
        items.append(
            InputArtifact(
                artifact_id=TEX_ARTIFACT,
                path="paper.tex",
                format=InputFormat.LATEX,
                role=InputRole.MANUSCRIPT,
                size=1,
            )
        )
    return tuple(sorted(items, key=lambda a: a.artifact_id))


def cite(
    ordinal: int,
    recs: Sequence[BibRecord],
    *,
    command: str | None = "cite",
    via: CitationVia = CitationVia.LATEX_COMMAND,
    keys: Sequence[str] | None = None,
) -> CitationOccurrence:
    return CitationOccurrence(
        occurrence_id=f"{TEX_ARTIFACT[:16]}:c{ordinal}",
        via=via,
        command=command,
        keys=tuple(keys) if keys is not None else tuple(r.key or "" for r in recs),
        resolved_record_ids=tuple(r.record_id for r in recs),
        location=SourceLocation(artifact_id=TEX_ARTIFACT, path="paper.tex", line=ordinal + 1),
    )


def match(record: BibRecord) -> MatchResult:
    return MatchResult(
        record_id=record.record_id,
        candidate_id="crossref:10.5555/x",
        work_cluster_id="doi:10.5555/x",
        comparisons=(),
        constraints=(),
        total_weight=40000,
        upper_threshold=20000,
        lower_threshold=4000,
        decision=MatchDecision.MATCH,
        trace=(),
    )


def coverage(provider: str, outcome: Outcome, reason: UnavailableReason | None = None) -> ProviderCoverage:
    if outcome is Outcome.UNAVAILABLE and reason is None:
        reason = UnavailableReason.TIMEOUT
    return ProviderCoverage(
        provider=provider,
        role=ProviderRole.SEARCH_REGISTRY,
        relevant_to_work_kind=True,
        outcome=outcome,
        unavailable_reason=reason,
        requests=0 if reason is UnavailableReason.DISABLED else 1,
    )


def verification(
    record: BibRecord,
    verdict: Verdict,
    *,
    rows: Sequence[ProviderCoverage] = (),
    status: RetractionStatus = RetractionStatus.NOT_CHECKED,
) -> VerificationResult:
    best = (
        match(record)
        if verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS, Verdict.METADATA_MISMATCH)
        else None
    )
    diffs: tuple[FieldDiff, ...] = ()
    if verdict is Verdict.VERIFIED_WITH_CORRECTIONS:
        diffs = (
            FieldDiff(
                record_id=record.record_id,
                logical_key=record.logical_key or "key:x",
                key=record.key,
                field="pages",
                op=DiffOp.ADD,
                before=None,
                after="1--2",
                basis=DiffBasis.RULE,
                rule_id="CP-META-001",
            ),
        )
    return VerificationResult(
        record_id=record.record_id,
        verdict=verdict,
        policy_version="test",
        best_match=best,
        field_differences=diffs,
        coverage=tuple(sorted(rows, key=lambda c: c.provider)),
        retraction=RetractionReport(status=status),
    )


def group(cls: str, members: Sequence[BibRecord], canonical: BibRecord) -> DuplicateGroup:
    ordered = sorted(members, key=lambda r: r.record_id)
    ids = [r.record_id for r in ordered]
    return DuplicateGroup.model_validate(
        {
            "group_id": DuplicateGroup.compute_id(ids),
            "class": cls,
            "members": [
                GroupMember(
                    record_id=r.record_id,
                    key=r.key,
                    logical_key=r.logical_key or "key:x",
                    raw_text=r.raw_text,
                )
                for r in ordered
            ],
            "cannot_link_checked_all_pairs": True,
            "canonical_record_id": canonical.record_id,
        }
    )


def related(a: str, b: str, kind: RelatedKind) -> RelatedLink:
    lo, hi = sorted((a, b))
    return RelatedLink(a=lo, b=hi, kind=kind, direction="a_to_b" if lo == a else "b_to_a")


def link(left: BibRecord, right: BibRecord) -> RecordLink:
    from citeproof.model.enums import LinkMethod

    return RecordLink(left_record_id=left.record_id, right_record_id=right.record_id, method=LinkMethod.KEY)


def issue(
    rule_id: str,
    record: BibRecord | None,
    *,
    category: RuleCategory = RuleCategory.STYLE,
    discriminator: str = "",
    baseline: BaselineState | None = BaselineState.NEW,
    severity: Severity = Severity.WARNING,
    suppressed: bool = False,
) -> Issue:
    lk = record.logical_key if record is not None else None
    return Issue(
        rule_id=rule_id,
        rule_version="1.0.0",
        severity=severity,
        category=category,
        message=f"{rule_id} finding",
        logical_key=lk,
        discriminator=discriminator,
        record_id=record.record_id if record is not None else None,
        key=record.key if record is not None else None,
        fingerprints=fingerprints(rule_id, lk, None, discriminator, None),
        baseline_state=baseline,
        suppressions=(
            (Suppression(kind=SuppressionKind.EXTERNAL, justification="accepted"),) if suppressed else ()
        ),
    )


def applicability(
    rule_id: str, *, na: int = 0, not_evaluable: int = 0, passed: int = 0, findings: int = 0, unknown: int = 0
) -> RuleApplicability:
    return RuleApplicability(
        rule_id=rule_id,
        evaluated=na + not_evaluable + passed + findings + unknown,
        not_applicable=na,
        not_evaluable=not_evaluable,
        passed=passed,
        findings=findings,
        unknown=unknown,
    )


def render_result(status: RenderStatus = RenderStatus.OK) -> RenderResult:
    style = StyleRef(kind=StyleKind.BST, name="plain", sha256="a" * 64, source="kpsewhich")
    engine = None if status is RenderStatus.UNAVAILABLE else EngineInfo(name="bibtex", version="0.99d")
    reason = "bibtex is not installed" if status is RenderStatus.UNAVAILABLE else None
    evidence = (
        None if status is RenderStatus.UNAVAILABLE else EvidenceRef(evidence_id="e" * 64, provider="bibtex")
    )
    return RenderResult(style=style, status=status, engine=engine, reason=reason, evidence=evidence)


def person(family: str, given: str | None = None, **extra: Any) -> Person:
    return Person(raw=f"{family}, {given}" if given else family, family=family, given=given, **extra)


def compute(
    result: AnalysisResult,
    *,
    arts: tuple[InputArtifact, ...] | None = None,
    authors: Sequence[Person] = (),
    backend: Backend = "unknown",
    duplicates_run: bool = True,
    style_rules: Mapping[str, str] | None = None,
    venue_index: VenueIndex | None = None,
    defs: Sequence[MetricDefinition] | None = None,
) -> StatsOutput:
    return compute_metrics(
        defs if defs is not None else definitions(),
        StatsInput(
            result=result,
            artifacts=arts if arts is not None else artifacts(),
            manuscript_authors=tuple(authors),
            backend=backend,
            duplicates_run=duplicates_run,
            style_rules=dict(style_rules or {}),
            venue_index=venue_index,
        ),
    )


def value(
    metrics: Iterable[MetricValue], key: str, population: Population = E, stratum: str = ""
) -> MetricValue:
    found = [m for m in metrics if m.key == key and m.population is population and m.stratum == stratum]
    assert len(found) == 1, (key, population, stratum, found)
    return found[0]


def summary(m: MetricValue) -> tuple[int, int | None, str | None, int, int]:
    """(numerator, denominator, value, excluded_unknown, not_applicable)."""
    return (m.numerator, m.denominator, m.value, m.excluded_unknown, m.not_applicable)


def keys_of(metrics: Iterable[MetricValue]) -> set[str]:
    return {m.key for m in metrics}
