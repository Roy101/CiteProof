"""A fixed, fully populated Report for the HTML report tests (test data only).

Every section of the report has content: verified and unverified references, a PDF reference
aligned with a .bib entry, issues with a suppression and baseline states, a correction, a
review-required entry, a duplicate group with a key migration, a related publication, a key
rename, citations, renderings (one produced, one unavailable), a style comparison, metrics,
rule descriptors, a manuscript suggestion and diagnostics. Values that would be dangerous if
they were not escaped (``<script>``, quotes, ampersands) appear in fields and messages.
"""

from __future__ import annotations

from typing import Any

from citeproof.core.diagnostics import diagnostic
from citeproof.model.base import sha256_hex
from citeproof.model.citation import CitationOccurrence
from citeproof.model.correction import Correction, FieldDiff
from citeproof.model.document import InputArtifact, StyleRef
from citeproof.model.duplicates import (
    ConsolidatedField,
    DuplicateGroup,
    GroupMember,
    KeyMigration,
    KeyMigrationMap,
    KeyRename,
    PairDecision,
    RelatedLink,
)
from citeproof.model.enums import (
    ApprovalState,
    BaselineState,
    CitationVia,
    Confidence,
    CorrectionMode,
    DiffBasis,
    DiffOp,
    DuplicateClass,
    IndependenceGroup,
    InputFormat,
    InputRole,
    LinkMethod,
    MatchDecision,
    Outcome,
    Population,
    ProviderRole,
    RecordSourceFormat,
    RelatedKind,
    RenderStatus,
    RetractionStatus,
    RuleCategory,
    RunMode,
    Severity,
    SignalStrength,
    StyleKind,
    SuppressionKind,
    SuppressionStatus,
    TriState,
    UnavailableReason,
    UpdateType,
    Verdict,
    WorkKind,
)
from citeproof.model.evidence import EngineInfo, EvidenceRef
from citeproof.model.fields import Uncertainty
from citeproof.model.issue import Fingerprints, Issue, Suppression
from citeproof.model.links import RecordLink
from citeproof.model.location import BBox, PdfRegion, SourceLocation
from citeproof.model.manifest import AnalysisResult, Report, RunManifest, SoftwareVersions, StateHashes
from citeproof.model.matching import ConstraintOutcome, FieldComparison, MatchResult, TraceStep
from citeproof.model.metrics import MetricValue, RuleApplicability, ratio_value
from citeproof.model.provider import UpdateNotice
from citeproof.model.record import BibRecord, DateParts
from citeproof.model.render import EngineFinding, RenderedEntry, RenderResult, StyleComparison, TokenOp
from citeproof.model.rules import RuleDescriptor
from citeproof.model.suggestion import ManuscriptSuggestion, ReviewRequired
from citeproof.model.verdict import ProviderCoverage, RetractionReport, Signal, VerificationResult
from tests.support.factories import make_field, make_person

__all__ = ["BIB_ID", "HOSTILE", "PDF_ID", "TEX_ID", "sample_report"]

BIB_ID = sha256_hex(b"refs.bib sample bytes")
PDF_ID = sha256_hex(b"paper.pdf sample bytes")
TEX_ID = sha256_hex(b"paper.tex sample bytes")
HOSTILE = "<script>alert('x')</script> & \"quoted\""


def _h(text: str) -> str:
    return sha256_hex(text.encode("utf-8"))


def _ev(provider: str, name: str, *paths: str) -> EvidenceRef:
    return EvidenceRef(evidence_id=_h(f"evidence:{provider}:{name}"), provider=provider, json_paths=paths)


def _fp(text: str) -> Fingerprints:
    return Fingerprints.model_validate(
        {"citeproofIdentity/v1": _h("id:" + text)[:32], "citeproofValue/v1": _h("value:" + text)[:32]}
    )


def _bib_loc(key: str, line: int) -> SourceLocation:
    return SourceLocation(
        artifact_id=BIB_ID, path="refs.bib", line=line, column=1, end_line=line + 5, end_column=2, logical=key
    )


def _record(ordinal: int, key: str, line: int, fields: dict[str, str], **extra: Any) -> BibRecord:
    loc = _bib_loc(key, line)
    values: dict[str, Any] = {
        "record_id": f"{BIB_ID[:16]}:{ordinal}",
        "artifact_id": BIB_ID,
        "ordinal": ordinal,
        "source_format": RecordSourceFormat.BIBTEX_ENTRY,
        "key": key,
        "logical_key": f"key:{key.casefold()}",
        "entry_type": "article",
        "original_entry_type": "Article",
        "fields": {name: make_field(name, value, location=loc) for name, value in sorted(fields.items())},
        "authors": (make_person(),),
        "raw_text": "@Article{"
        + key
        + ",\n"
        + "".join(f"  {k} = {{{v}}},\n" for k, v in sorted(fields.items()))
        + "}",
        "location": loc,
    }
    values.update(extra)
    return BibRecord(**values)


def _records() -> tuple[BibRecord, ...]:
    he = _record(
        0,
        "he2016deep",
        1,
        {
            "title": "Deep Residual Learning for Image Recognition",
            "doi": "10.1109/CVPR.2016.90",
            "year": "2016",
        },
    )
    hez = _record(
        1,
        "HeZRS16",
        8,
        {
            "title": "Deep residual learning for image recognition",
            "doi": "10.1109/cvpr.2016.90",
            "year": "2016",
        },
    )
    ghost = _record(2, "ghost2021", 15, {"title": HOSTILE, "year": "2021"})
    offline = _record(3, "offline2020", 22, {"title": "A Work Nobody Could Check", "year": "2020"})
    preprint = _record(
        4,
        "he2015arxiv",
        29,
        {"title": "Deep Residual Learning for Image Recognition", "eprint": "1512.03385"},
    )
    pdf_loc = SourceLocation(
        artifact_id=PDF_ID,
        path="paper.pdf",
        pdf_page=9,
        page_label="9",
        regions=(PdfRegion(page=9, bbox=BBox(x0=7200, top=10000, x1=50000, bottom=11200)),),
    )
    printed = BibRecord(
        record_id=f"{PDF_ID[:16]}:0",
        artifact_id=PDF_ID,
        ordinal=0,
        source_format=RecordSourceFormat.PDF_REFERENCE,
        label="[1]",
        logical_key="pdf:" + _h("printed")[:16],
        entry_type="misc",
        original_entry_type="misc",
        fields={
            "title": make_field("title", "Deep residual learning for image recognition", location=pdf_loc),
            "year": make_field("year", "2016", location=pdf_loc),
        },
        authors=(
            make_person("He", "K."),
            make_person("Zhang", "X."),
            make_person("Ren", "S."),
            make_person("Sun", "J."),
        ),
        issued=DateParts(year=2016),
        raw_text="[1] K. He, X. Zhang, S. Ren, J. Sun. Deep residual learning for image recognition. CVPR, 2016.",
        location=pdf_loc,
        uncertainty=Uncertainty(confidence=Confidence.MEDIUM, reasons=("dehyphenation_ambiguous",)),
    )
    return (he, hez, ghost, offline, preprint, printed)


def _coverage(found: tuple[str, ...], not_found: tuple[str, ...] = ()) -> tuple[ProviderCoverage, ...]:
    rows = [
        ProviderCoverage(
            provider=p,
            role=ProviderRole.SEARCH_REGISTRY,
            relevant_to_work_kind=True,
            outcome=Outcome.FOUND,
            requests=1,
        )
        for p in found
    ]
    rows += [
        ProviderCoverage(
            provider=p,
            role=ProviderRole.SEARCH_REGISTRY,
            relevant_to_work_kind=True,
            outcome=Outcome.NOT_FOUND,
            requests=1,
        )
        for p in not_found
    ]
    rows.append(
        ProviderCoverage(
            provider="semanticscholar",
            role=ProviderRole.SEARCH_REGISTRY,
            relevant_to_work_kind=False,
            outcome=Outcome.UNAVAILABLE,
            unavailable_reason=UnavailableReason.RATE_LIMITED,
            requests=1,
        )
    )
    return tuple(sorted(rows, key=lambda c: c.provider))


def _match(record_id: str) -> MatchResult:
    return MatchResult(
        record_id=record_id,
        candidate_id="crossref:10.1109/cvpr.2016.90",
        work_cluster_id="doi:10.1109/cvpr.2016.90",
        comparisons=(
            FieldComparison(
                field="title",
                comparator="title.indel_ratio@1",
                left="deep residual learning for image recognition",
                right="deep residual learning for image recognition",
                score=1.0,
                level="exact",
                weight=10814,
            ),
            FieldComparison(
                field="year", comparator="year.exact@1", left="2016", right="2016", level="exact", weight=4087
            ),
            FieldComparison(
                field="pages",
                comparator="pages.same@1",
                left=None,
                right="770--778",
                level="missing",
                weight=0,
            ),
        ),
        constraints=(
            ConstraintOutcome(constraint_id="year.tolerance@1", result=TriState.TRUE, detail="distance=0"),
        ),
        total_weight=14901,
        upper_threshold=12000,
        lower_threshold=4000,
        decision=MatchDecision.MATCH,
        trace=(TraceStep(step="threshold", rule="match.threshold@1", result="match"),),
    )


def _verifications(records: tuple[BibRecord, ...]) -> tuple[VerificationResult, ...]:
    he, hez, ghost, offline, _preprint, _printed = records
    pages = FieldDiff(
        record_id=he.record_id,
        logical_key="key:he2016deep",
        key="he2016deep",
        field="pages",
        op=DiffOp.ADD,
        before=None,
        after="770--778",
        basis=DiffBasis.IDENTIFIER_LOOKUP,
        evidence=(_ev("crossref", "he", "$.message.page"),),
        agreeing_lineages=("crossref", "openalex"),
    )
    retraction = RetractionReport(
        status=RetractionStatus.CORRECTED,
        notices=(
            UpdateNotice(
                type=UpdateType.ERRATUM,
                notice_doi="10.1109/erratum.1",
                source="publisher",
                evidence=_ev("crossref", "he", "$.message.updated-by"),
            ),
        ),
        sources_checked=("crossref", "openalex"),
        sources_unavailable=("retraction_watch",),
    )
    return (
        VerificationResult(
            record_id=he.record_id,
            verdict=Verdict.VERIFIED_WITH_CORRECTIONS,
            policy_version="1.0.0",
            work_kind=WorkKind.PROCEEDINGS_ARTICLE,
            best_match=_match(he.record_id),
            coverage=_coverage(("crossref", "openalex")),
            field_differences=(pages,),
            retraction=retraction,
            trace=(
                TraceStep(step="identifier.doi.resolve", rule="verdict.row@1", result="found"),
                TraceStep(
                    step="decision", rule="verdict.row7@1", result="VERIFIED_WITH_CORRECTIONS", detail="row 7"
                ),
            ),
        ),
        VerificationResult(
            record_id=hez.record_id,
            verdict=Verdict.VERIFIED,
            policy_version="1.0.0",
            work_kind=WorkKind.PROCEEDINGS_ARTICLE,
            best_match=_match(hez.record_id),
            coverage=_coverage(("crossref", "openalex")),
            retraction=RetractionReport(status=RetractionStatus.NONE_FOUND, sources_checked=("crossref",)),
        ),
        VerificationResult(
            record_id=ghost.record_id,
            verdict=Verdict.UNVERIFIED,
            policy_version="1.0.0",
            work_kind=WorkKind.JOURNAL_ARTICLE,
            coverage=_coverage((), ("crossref", "openalex")),
            signals=(
                Signal(
                    code="internal.page_range_implausible",
                    strength=SignalStrength.WEAK,
                    independence_group=IndependenceGroup.INTERNAL,
                    basis_confidence=Confidence.EXACT,
                    detail=HOSTILE,
                ),
            ),
        ),
        VerificationResult(
            record_id=offline.record_id,
            verdict=Verdict.NOT_CHECKED,
            policy_version="1.0.0",
            coverage=(
                ProviderCoverage(
                    provider="crossref",
                    role=ProviderRole.SEARCH_REGISTRY,
                    relevant_to_work_kind=True,
                    outcome=Outcome.UNAVAILABLE,
                    unavailable_reason=UnavailableReason.OFFLINE,
                    requests=0,
                ),
            ),
        ),
    )


def _issue(rule: str, category: RuleCategory, severity: Severity, message: str, **extra: Any) -> Issue:
    values: dict[str, Any] = {
        "rule_id": rule,
        "rule_version": "1.0.0",
        "severity": severity,
        "category": category,
        "message": message,
        "fingerprints": _fp(rule + message),
        "baseline_state": BaselineState.NEW,
        "suppressions": (),
    }
    values.update(extra)
    return Issue(**values)


def _issues(records: tuple[BibRecord, ...]) -> tuple[Issue, ...]:
    he, hez, ghost, offline, _preprint, printed = records
    items = (
        _issue(
            "CP-META-013",
            RuleCategory.METADATA,
            Severity.INFO,
            "pages of 'he2016deep' are missing; crossref has '770--778'.",
            record_id=he.record_id,
            key="he2016deep",
            logical_key="key:he2016deep",
            field="pages",
            location=he.location,
            expected="770--778",
            evidence=(_ev("crossref", "he", "$.message.page"), _ev("crossref", "he", "$.message.title")),
            baseline_state=BaselineState.UNCHANGED,
        ),
        _issue(
            "CP-DUP-001",
            RuleCategory.DUPLICATES,
            Severity.WARNING,
            "'he2016deep' and 'HeZRS16' are the same publication.",
            record_id=hez.record_id,
            key="HeZRS16",
            location=hez.location,
        ),
        _issue(
            "CP-INT-006",
            RuleCategory.INTEGRITY,
            Severity.INFO,
            f"'ghost2021' could not be confirmed: {HOSTILE}",
            record_id=ghost.record_id,
            key="ghost2021",
            location=ghost.location,
            suppressions=(
                Suppression(kind=SuppressionKind.EXTERNAL, justification="Internal report, not indexed."),
            ),
        ),
        _issue(
            "CP-SYN-004",
            RuleCategory.SYNTAX,
            Severity.ERROR,
            "@article 'offline2020' lacks required field 'journal'.",
            record_id=offline.record_id,
            key="offline2020",
            field="journal",
            location=offline.location,
        ),
        _issue(
            "CP-EXT-001",
            RuleCategory.EXTRACTION,
            Severity.INFO,
            "Reference [1] was extracted with medium confidence.",
            record_id=printed.record_id,
            location=printed.location,
            baseline_state=BaselineState.UPDATED,
            suppressions=(
                Suppression(
                    kind=SuppressionKind.IN_SOURCE,
                    status=SuppressionStatus.UNDER_REVIEW,
                    justification="Checking the layout.",
                ),
            ),
        ),
        _issue(
            "CP-COV-003",
            RuleCategory.COVERAGE,
            Severity.OFF,
            "Fixed since the baseline.",
            baseline_state=BaselineState.ABSENT,
        ),
    )
    return items


def _correction(records: tuple[BibRecord, ...]) -> Correction:
    he = records[0]
    diffs = (
        FieldDiff(
            record_id=he.record_id,
            logical_key="key:he2016deep",
            key="he2016deep",
            field="pages",
            op=DiffOp.ADD,
            before=None,
            after="770--778",
            basis=DiffBasis.IDENTIFIER_LOOKUP,
            evidence=(_ev("crossref", "he", "$.message.page"),),
            agreeing_lineages=("crossref", "openalex"),
        ),
        FieldDiff(
            record_id=he.record_id,
            logical_key="key:he2016deep",
            key="he2016deep",
            field="doi",
            op=DiffOp.CHANGE,
            before="10.1109/CVPR.2016.90",
            after="10.1109/cvpr.2016.90",
            basis=DiffBasis.RULE,
            rule_id="CP-INT-008",
        ),
    )
    return Correction(
        correction_id=Correction.compute_id(diffs),
        record_id=he.record_id,
        key="he2016deep",
        diffs=diffs,
        mode=CorrectionMode.SUGGEST,
        state=ApprovalState.PROPOSED,
        reason="Values confirmed by two independent registries.",
    )


def _group(records: tuple[BibRecord, ...]) -> DuplicateGroup:
    he, hez = records[0], records[1]
    ids = sorted((he.record_id, hez.record_id))
    group_id = DuplicateGroup.compute_id(ids)
    members = (
        GroupMember(
            record_id=he.record_id,
            key="he2016deep",
            logical_key="key:he2016deep",
            raw_text=he.raw_text,
            citation_count=1,
        ),
        GroupMember(
            record_id=hez.record_id,
            key="HeZRS16",
            logical_key="key:hezrs16",
            raw_text=hez.raw_text,
            citation_count=2,
        ),
    )
    return DuplicateGroup.model_validate(
        {
            "group_id": group_id,
            "class": DuplicateClass.CONFIRMED,
            "members": members,
            "pairs": (
                PairDecision.model_validate(
                    {"a": ids[0], "b": ids[1], "class": DuplicateClass.CONFIRMED, "rule_ids": ("CP-DUP-001",)}
                ),
            ),
            "cannot_link_checked_all_pairs": True,
            "triggered_rule_ids": ("CP-DUP-001", "CP-DUP-003"),
            "canonical_record_id": hez.record_id,
            "canonical_reason": ("most cited (2 > 1)",),
            "consolidation": (
                ConsolidatedField(
                    field="title",
                    value="Deep residual learning for image recognition",
                    source="entry:HeZRS16",
                    rule="canonical@1",
                    conflicts=("Deep Residual Learning for Image Recognition",),
                ),
            ),
            "key_migrations": (
                KeyMigration.model_validate(
                    {
                        "from": "he2016deep",
                        "to": "HeZRS16",
                        "from_record_id": he.record_id,
                        "group_id": group_id,
                        "class": DuplicateClass.CONFIRMED,
                    }
                ),
            ),
            "refused_merges": ("sparseX: different DOI (cannot-link doi.conflict)",),
        }
    )


def _renders() -> tuple[RenderResult, ...]:
    plain = StyleRef(kind=StyleKind.BST, name="plain", sha256=_h("plain.bst"), source="kpsewhich")
    apa = StyleRef(kind=StyleKind.CSL, name="apa", sha256=_h("apa.csl"), source="csl-snapshot@abc")
    return (
        RenderResult(
            style=plain,
            status=RenderStatus.OK_WITH_WARNINGS,
            engine=EngineInfo(name="bibtex", version="0.99e", isolation="bwrap"),
            entries=(
                RenderedEntry(key="he2016deep", label="1", text="K. He. Deep residual learning. 2016."),
            ),
            findings=(
                EngineFinding(code="bibtex.warning.empty_field", key="offline2020", field="journal", line=12),
            ),
            evidence=_ev("render", "plain"),
        ),
        RenderResult(style=apa, status=RenderStatus.UNAVAILABLE, reason="pandoc is not installed"),
    )


def _metrics() -> tuple[MetricValue, ...]:
    return (
        MetricValue(
            key="entry_verified_rate",
            version="1.0.0",
            kind="ratio",
            population=Population.ORIGINAL_ENTRIES,
            numerator=2,
            denominator=3,
            value=ratio_value(2, 3),
            excluded_unknown=1,
        ),
        MetricValue(
            key="verdict_distribution",
            version="1.0.0",
            kind="distribution",
            population=Population.ORIGINAL_ENTRIES,
            numerator=4,
            breakdown={"VERIFIED": 1, "NOT_CHECKED": 1, "UNVERIFIED": 1, "VERIFIED_WITH_CORRECTIONS": 1},
        ),
        MetricValue(
            key="duplicate_cluster_count",
            version="1.0.0",
            kind="count",
            population=Population.UNIQUE_PUBLICATIONS,
            stratum="article",
            numerator=1,
            value="1",
        ),
    )


def _rules() -> tuple[RuleDescriptor, ...]:
    def d(rid: str, name: str, cat: RuleCategory, sev: Severity, **extra: Any) -> RuleDescriptor:
        values: dict[str, Any] = {
            "id": rid,
            "name": name,
            "version": "1.0.0",
            "category": cat,
            "description": name.replace("-", " "),
            "default_severity": sev,
            "effective_severity": sev,
        }
        values.update(extra)
        return RuleDescriptor(**values)

    return (
        d("CP-COV-003", "no-citations-detected", RuleCategory.COVERAGE, Severity.WARNING),
        d("CP-DUP-001", "confirmed-duplicate", RuleCategory.DUPLICATES, Severity.WARNING),
        d("CP-EXT-001", "low-confidence-extraction", RuleCategory.EXTRACTION, Severity.INFO),
        d("CP-INT-006", "unverified-reference", RuleCategory.INTEGRITY, Severity.INFO),
        d(
            "CP-META-013",
            "pages-mismatch",
            RuleCategory.METADATA,
            Severity.INFO,
            deprecated=True,
            replaced_by=("CP-META-099",),
        ),
        d(
            "CP-SYN-004",
            "missing-required-field",
            RuleCategory.SYNTAX,
            Severity.ERROR,
            effective_severity=Severity.WARNING,
        ),
    )


def sample_report() -> Report:
    """The fixed sample report (validated by the models on every call)."""
    records = _records()
    he, hez, ghost, _offline, preprint, printed = records
    group = _group(records)
    correction = _correction(records)
    tex_loc = SourceLocation(artifact_id=TEX_ID, path="paper.tex", line=12, column=5, pdf_page=1)
    result = AnalysisResult.canonical(
        records=records,
        citations=(
            CitationOccurrence(
                occurrence_id=f"{TEX_ID[:16]}:c0",
                via=CitationVia.LATEX_COMMAND,
                command="citep",
                keys=("he2016deep", "HeZRS16"),
                resolved_record_ids=(he.record_id, hez.record_id),
                location=tex_loc,
            ),
            CitationOccurrence(
                occurrence_id=f"{PDF_ID[:16]}:c0",
                via=CitationVia.PDF_TEXT,
                labels=("1",),
                resolved_record_ids=(printed.record_id,),
                location=SourceLocation(artifact_id=PDF_ID, path="paper.pdf", pdf_page=2, page_label="ii"),
            ),
        ),
        record_links=(
            RecordLink(
                left_record_id=hez.record_id,
                right_record_id=printed.record_id,
                method=LinkMethod.METADATA,
                uncertainty=Uncertainty(confidence=Confidence.HIGH),
            ),
        ),
        verifications=_verifications(records),
        issues=_issues(records),
        corrections=(correction,),
        duplicate_groups=(group,),
        related_links=(
            RelatedLink(
                a=min(preprint.record_id, f"group:{group.group_id}"),
                b=max(preprint.record_id, f"group:{group.group_id}"),
                kind=RelatedKind.PREPRINT_OF,
                direction="a_to_b" if preprint.record_id < f"group:{group.group_id}" else "b_to_a",
                rule_ids=("CP-DUP-005",),
                evidence=(_ev("arxiv", "preprint", "$.feed.entry.doi"),),
            ),
        ),
        key_migration_map=KeyMigrationMap(
            tool_version="0.1.0",
            config_hash=_h("config"),
            snapshot_id=_h("snapshot"),
            migrations=group.key_migrations,
        ),
        key_renames=(KeyRename(record_id=ghost.record_id, from_key="ghost2021", to_key="ghost2021_2"),),
        renders=_renders(),
        style_comparisons=(
            StyleComparison(
                expected_record_id=hez.record_id,
                actual_record_id=printed.record_id,
                key="HeZRS16",
                link_method="metadata",
                style=_renders()[0].style,
                level="strict",
                expected="K. He, X. Zhang, S. Ren, and J. Sun. Deep residual learning. In CVPR, 2016.",
                actual="K. He, X. Zhang, S. Ren, J. Sun. Deep residual learning. CVPR, 2016.",
                token_ratio=0.875,
                ops=(
                    TokenOp(
                        op="equal", expected="K. He, X. Zhang, S. Ren,", actual="K. He, X. Zhang, S. Ren,"
                    ),
                    TokenOp(op="delete", expected="and", actual=""),
                    TokenOp(
                        op="equal",
                        expected="J. Sun. Deep residual learning.",
                        actual="J. Sun. Deep residual learning.",
                    ),
                    TokenOp(op="replace", expected="In CVPR,", actual="CVPR,"),
                    TokenOp(op="insert", expected="", actual="<b>"),
                    TokenOp(op="equal", expected="2016.", actual="2016."),
                ),
            ),
        ),
        metrics=_metrics(),
        rule_applicability=(
            RuleApplicability(
                rule_id="CP-DUP-001",
                evaluated=6,
                not_applicable=0,
                not_evaluable=0,
                passed=5,
                findings=1,
                unknown=0,
            ),
            RuleApplicability(
                rule_id="CP-SYN-004",
                evaluated=6,
                not_applicable=1,
                not_evaluable=0,
                passed=4,
                findings=1,
                unknown=0,
            ),
            RuleApplicability(
                rule_id="CP-ZZZ-999",
                evaluated=1,
                not_applicable=0,
                not_evaluable=1,
                passed=0,
                findings=0,
                unknown=0,
            ),
        ),
        diagnostics=(
            diagnostic("bib.crossref_missing", {"parent": "proc2016", "key": "he2016deep"}, he.location),
            diagnostic("bbl.backend_unknown"),
        ),
        suggestions=(
            ManuscriptSuggestion(
                location=tex_loc,
                record_id=he.record_id,
                key="he2016deep",
                rule_ids=("CP-DUP-003",),
                original_text="\\citep{he2016deep,HeZRS16}",
                proposed_text="\\citep{HeZRS16}",
            ),
            ManuscriptSuggestion(
                location=SourceLocation(artifact_id=TEX_ID, path="paper.tex", line=30),
                page_unavailable_reason="location_not_mapped",
                key="ghost2021",
                rule_ids=("CP-COV-001",),
                original_text="\\cite{ghost2021}",
                proposed_text=None,
            ),
        ),
        review_required=(
            ReviewRequired(record_id=ghost.record_id, key="ghost2021", reasons=("verdict:UNVERIFIED",)),
        ),
    )
    manifest = RunManifest(
        command="check",
        stages_run=(
            "ingest",
            "parse",
            "normalize",
            "align",
            "retrieve",
            "resolve",
            "verdict",
            "duplicates",
            "consistency",
            "render",
            "rules",
            "corrections",
            "stats",
            "report",
        ),
        mode=RunMode.REPLAY,
        inputs=tuple(
            sorted(
                (
                    InputArtifact(
                        artifact_id=BIB_ID,
                        path="refs.bib",
                        format=InputFormat.BIBTEX,
                        role=InputRole.BIBLIOGRAPHY,
                        size=1234,
                        encoding="utf-8",
                    ),
                    InputArtifact(
                        artifact_id=PDF_ID,
                        path="paper.pdf",
                        format=InputFormat.PDF,
                        role=InputRole.MANUSCRIPT,
                        size=56789,
                    ),
                    InputArtifact(
                        artifact_id=TEX_ID,
                        path="paper.tex",
                        format=InputFormat.LATEX,
                        role=InputRole.MANUSCRIPT,
                        size=4321,
                        encoding="utf-8",
                    ),
                ),
                key=lambda a: a.artifact_id,
            )
        ),
        config_hash=_h("config"),
        rules_hash=_h("rules"),
        state=StateHashes(
            suppressions_sha256=_h("suppressions"),
            baseline_sha256=_h("baseline"),
            approvals_sha256=_h("approvals"),
        ),
        style=StyleRef(kind=StyleKind.BST, name="plain", sha256=_h("plain.bst"), source="kpsewhich"),
        versions=SoftwareVersions(
            citeproof="0.1.0",
            python="3.12.15",
            unicodedata="15.0.0",
            packages={"pybtex": "0.26.1", "bibtexparser": "2.1.0"},
            engines=(EngineInfo(name="bibtex", version="0.99e", isolation="bwrap"),),
            plugins={"citeproof-extra": "1.2.3"},
            data={"rules": _h("rules-data"), "metrics": _h("metrics-data")},
            datasets={"retraction_watch": "2026-12-01@" + _h("rw")},
        ),
        snapshot_id=_h("snapshot"),
        as_of_date="2026-12-11",
        providers_enabled=("crossref", "openalex"),
        result_hash=result.content_hash(),
        host="build-host.example",
    )
    return Report(manifest=manifest, result=result, rules=_rules())
