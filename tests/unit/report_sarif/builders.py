"""Hand-built reports for the SARIF tests: a .bib project, a PDF + LaTeX project and an empty run.

Every model goes through its validators; nothing here is used outside the tests.
"""

from __future__ import annotations

from citeproof.core.hashing import state_hashes
from citeproof.core.rules.fingerprints import fingerprints
from citeproof.model.base import sha256_hex
from citeproof.model.correction import Correction, FieldDiff
from citeproof.model.document import InputArtifact
from citeproof.model.enums import (
    BaselineState,
    CorrectionMode,
    DiffBasis,
    DiffOp,
    InputFormat,
    InputRole,
    ProvenanceKind,
    RecordSourceFormat,
    RuleCategory,
    RunMode,
    Severity,
    SuppressionKind,
    SuppressionStatus,
)
from citeproof.model.evidence import EngineInfo, EvidenceRef
from citeproof.model.fields import FieldValue, Provenance
from citeproof.model.issue import Issue, Suppression
from citeproof.model.location import BBox, PdfRegion, SourceLocation
from citeproof.model.manifest import AnalysisResult, Report, RunManifest, SoftwareVersions
from citeproof.model.matching import TraceStep
from citeproof.model.record import BibRecord
from citeproof.model.rules import RuleDescriptor

__all__ = ["BIB_ID", "PDF_ID", "TEX_ID", "bib_report", "empty_report", "pdf_report", "rules"]

BIB_ID = sha256_hex(b"refs.bib bytes")
PDF_ID = sha256_hex(b"paper.pdf bytes")
TEX_ID = sha256_hex(b"intro part.tex bytes")
EVIDENCE_ID = sha256_hex(b"crossref exchange")


def rules() -> tuple[RuleDescriptor, ...]:
    def d(rid: str, name: str, cat: RuleCategory, sev: Severity, **kw: object) -> RuleDescriptor:
        return RuleDescriptor.model_validate(
            {
                "id": rid,
                "name": name,
                "version": "1.0.0",
                "category": cat,
                "description": f"{name.replace('-', ' ').capitalize()}.",
                "default_severity": sev,
                "effective_severity": kw.pop("effective", sev),
                **kw,
            }
        )

    out = (
        d("CP-COV-003", "no-citations", RuleCategory.COVERAGE, Severity.WARNING),
        d("CP-COV-001", "cited-key-missing", RuleCategory.COVERAGE, Severity.ERROR),
        d("CP-DUP-001", "duplicate-identifier", RuleCategory.DUPLICATES, Severity.WARNING, tags=("doi",)),
        d(
            "CP-META-002",
            "title-mismatch",
            RuleCategory.METADATA,
            Severity.WARNING,
            tags=("title", "metadata"),
            help_uri="https://example.org/rules/CP-META-002",
        ),
        d(
            "CP-META-099",
            "old-title-check",
            RuleCategory.METADATA,
            Severity.WARNING,
            deprecated=True,
            replaced_by=("CP-META-002",),
        ),
        d("CP-STAT-001", "retracted", RuleCategory.STATUS, Severity.ERROR),
        d("CP-STYLE-005", "doi-in-url", RuleCategory.STYLE, Severity.INFO, effective=Severity.WARNING),
        d("CP-SYN-004", "duplicate-key", RuleCategory.SYNTAX, Severity.ERROR),
        d(
            "CP-EXT-001",
            "uncertain-extraction",
            RuleCategory.EXTRACTION,
            Severity.OFF,
            effective=Severity.INFO,
        ),
    )
    return tuple(sorted(out, key=lambda r: r.id))


def _versions() -> SoftwareVersions:
    return SoftwareVersions(
        citeproof="1.0.0",
        python="3.12.15",
        unicodedata="15.1.0",
        packages={"bibtexparser": "2.0.0b8", "rapidfuzz": "3.14.3"},
        engines=(EngineInfo(name="bibtex", version="0.99e", isolation="bwrap"),),
        data={"rules": "1" * 64},
    )


def _report(
    inputs: tuple[InputArtifact, ...],
    records: tuple[BibRecord, ...],
    issues: tuple[Issue, ...],
    *,
    command: str = "check",
    baseline: bool = False,
) -> Report:
    result = AnalysisResult.canonical(records=records, issues=issues)
    manifest = RunManifest(
        command=command,
        stages_run=("ingest", "parse", "rules", "report"),
        mode=RunMode.REPLAY,
        inputs=tuple(sorted(inputs, key=lambda a: a.artifact_id)),
        config_hash="a" * 64,
        rules_hash="b" * 64,
        state=state_hashes((), [] if baseline else None, ()),
        versions=_versions(),
        snapshot_id="c" * 64,
        as_of_date="2026-12-11",
        providers_enabled=("crossref", "doi_ra"),
        result_hash=result.content_hash(),
        host="build-host",
    )
    return Report(manifest=manifest, result=result, rules=rules())


def _loc(
    artifact: str, path: str, line: int, col: int, end_line: int, end_col: int, b0: int, b1: int, logical: str
) -> SourceLocation:
    return SourceLocation(
        artifact_id=artifact,
        path=path,
        line=line,
        column=col,
        end_line=end_line,
        end_column=end_col,
        byte_start=b0,
        byte_end=b1,
        logical=logical,
    )


def _record(
    ordinal: int,
    key: str | None,
    logical_key: str,
    loc: SourceLocation,
    *,
    artifact: str = BIB_ID,
    fmt: RecordSourceFormat = RecordSourceFormat.BIBTEX_ENTRY,
    label: str | None = None,
) -> BibRecord:
    prov = Provenance(kind=ProvenanceKind.INPUT, location=loc)
    return BibRecord(
        record_id=f"{artifact[:16]}:{ordinal}",
        artifact_id=artifact,
        ordinal=ordinal,
        source_format=fmt,
        key=key,
        label=label,
        logical_key=logical_key,
        entry_type="article",
        original_entry_type="Article",
        fields={
            "title": FieldValue(name="title", raw="{Deep} Learning", value="Deep Learning", provenance=prov)
        },
        raw_text="@Article{...}",
        location=loc,
    )


def _issue(
    rule_id: str,
    severity: Severity,
    category: RuleCategory,
    message: str,
    rec: BibRecord | None,
    *,
    field: str | None = None,
    location: SourceLocation | None = None,
    key: str | None = None,
    original: str | None = None,
    **kw: object,
) -> Issue:
    lk = rec.logical_key if rec is not None else (f"key:{key.casefold()}" if key else None)
    data: dict[str, object] = {
        "rule_id": rule_id,
        "rule_version": "1.0.0",
        "severity": severity,
        "category": category,
        "message": message,
        "logical_key": lk,
        "record_id": rec.record_id if rec is not None else None,
        "key": rec.key if rec is not None else key,
        "field": field,
        "location": location if location is not None else (rec.location if rec is not None else None),
        "original": original,
        "fingerprints": fingerprints(rule_id, lk, field, "", original),
        "suppressions": (),
    }
    data.update(kw)
    return Issue.model_validate(data)


def bib_report(*, baseline: bool = False) -> Report:
    """refs.bib with a repeated key, a field finding with a correction, suppression and related locations."""
    smith = _record(
        0, "Smith2020", "key:smith2020", _loc(BIB_ID, "refs.bib", 1, 1, 6, 2, 0, 140, "Smith2020")
    )
    smith_dup = _record(
        1, "smith2020", "key:smith2020#1", _loc(BIB_ID, "refs.bib", 8, 1, 12, 2, 142, 260, "smith2020")
    )
    muller = _record(
        2, "müller2019", "key:müller2019", _loc(BIB_ID, "refs.bib", 14, 1, 20, 2, 262, 400, "müller2019")
    )
    title_loc = _loc(BIB_ID, "refs.bib", 16, 11, 16, 36, 300, 326, "müller2019.title")
    ref = EvidenceRef(evidence_id=EVIDENCE_ID, provider="crossref", json_paths=("$.message.title[0]",))
    diff = FieldDiff(
        record_id=muller.record_id,
        logical_key="key:müller2019",
        key="müller2019",
        field="title",
        op=DiffOp.CHANGE,
        before="{Deep} Learning",
        after="{Deep} Learning in Practice",
        basis=DiffBasis.IDENTIFIER_LOOKUP,
        evidence=(ref,),
        rule_id="CP-META-002",
        agreeing_lineages=("crossref",),
    )
    fix = Correction(
        correction_id=Correction.compute_id((diff,)),
        record_id=muller.record_id,
        key="müller2019",
        diffs=(diff,),
        mode=CorrectionMode.SUGGEST,
    )
    directive = SourceLocation(
        artifact_id=BIB_ID, path="refs.bib", line=13, column=1, end_line=13, end_column=60
    )
    issues = [
        _issue(
            "CP-STAT-001",
            Severity.ERROR,
            RuleCategory.STATUS,
            "'Smith2020' has been retracted.",
            smith,
            evidence=(ref,),
        ),
        _issue(
            "CP-SYN-004",
            Severity.ERROR,
            RuleCategory.SYNTAX,
            "Key 'smith2020' repeats 'Smith2020'.",
            smith_dup,
            related_locations=(smith.location, smith.location),
        ),
        _issue(
            "CP-META-002",
            Severity.WARNING,
            RuleCategory.METADATA,
            "Title of 'müller2019' differs from Crossref.",
            muller,
            field="title",
            location=title_loc,
            original="{Deep} Learning",
            expected="Deep Learning in Practice",
            evidence=(ref,),
            correction_policy=CorrectionMode.SUGGEST,
            fix=fix,
            trace=(
                TraceStep(
                    step="condition.similarity",
                    rule="CP-META-002@1.0.0",
                    result="true",
                    detail="score=0.774194",
                ),
            ),
        ),
        _issue(
            "CP-STYLE-005",
            Severity.WARNING,
            RuleCategory.STYLE,
            "'müller2019' stores a DOI resolver URL in url.",
            muller,
            field="url",
            suppressions=(
                Suppression(
                    kind=SuppressionKind.IN_SOURCE,
                    status=SuppressionStatus.ACCEPTED,
                    justification="publisher requires the resolver URL",
                    location=directive,
                ),
            ),
        ),
        _issue("CP-COV-003", Severity.WARNING, RuleCategory.COVERAGE, "The manuscript cites nothing.", None),
        _issue(
            "X-LOCAL-001", Severity.INFO, RuleCategory.METADATA, "Local plugin note.", smith, field="note"
        ),
    ]
    if baseline:
        states = [
            BaselineState.NEW,
            BaselineState.UNCHANGED,
            BaselineState.UPDATED,
            BaselineState.UNCHANGED,
            BaselineState.NEW,
            BaselineState.NEW,
        ]
        issues = [i.model_copy(update={"baseline_state": s}) for i, s in zip(issues, states, strict=True)]
        gone = _issue(
            "CP-DUP-001",
            Severity.OFF,
            RuleCategory.DUPLICATES,
            "Previously reported issue is gone.",
            None,
            key="lee2019",
            baseline_state=BaselineState.ABSENT,
        )
        issues.append(gone.model_copy(update={"location": None}))
    art = InputArtifact(
        artifact_id=BIB_ID,
        path="refs.bib",
        format=InputFormat.BIBTEX,
        role=InputRole.BIBLIOGRAPHY,
        size=400,
        encoding="utf-8",
    )
    return _report((art,), (smith, smith_dup, muller), tuple(issues), baseline=baseline)


def pdf_report() -> Report:
    """A keyless PDF reference (page + bounding boxes) and a citation in a .tex path with a space."""
    pdf_loc = SourceLocation(
        artifact_id=PDF_ID,
        path="paper.pdf",
        pdf_page=9,
        page_label="ix",
        regions=(
            PdfRegion(page=9, bbox=BBox(x0=7200, top=60000, x1=54000, bottom=61250)),
            PdfRegion(page=10, bbox=BBox(x0=7200, top=7200, x1=30000, bottom=8000)),
        ),
    )
    pdf_rec = _record(
        0,
        None,
        "pdf:0123456789abcdef",
        pdf_loc,
        artifact=PDF_ID,
        fmt=RecordSourceFormat.PDF_REFERENCE,
        label="[12]",
    )
    cite_loc = _loc(TEX_ID, "chapters/intro part.tex", 4, 17, 4, 32, 90, 105, "cite.ghost2021")
    issues = (
        _issue(
            "CP-EXT-001", Severity.INFO, RuleCategory.EXTRACTION, "Reference [12] spans two pages.", pdf_rec
        ),
        _issue(
            "CP-META-002",
            Severity.WARNING,
            RuleCategory.METADATA,
            "Title of [12] differs from Crossref.",
            pdf_rec,
            field="title",
        ),
        _issue(
            "CP-COV-001",
            Severity.ERROR,
            RuleCategory.COVERAGE,
            "'ghost2021' is cited but not defined.",
            None,
            key="ghost2021",
            location=cite_loc,
        ),
    )
    inputs = (
        InputArtifact(
            artifact_id=PDF_ID,
            path="paper.pdf",
            format=InputFormat.PDF,
            role=InputRole.MANUSCRIPT,
            size=90222,
        ),
        InputArtifact(
            artifact_id=TEX_ID,
            path="chapters/intro part.tex",
            format=InputFormat.LATEX,
            role=InputRole.MANUSCRIPT,
            size=962,
            encoding="utf-8",
        ),
    )
    return _report(inputs, (pdf_rec,), issues)


def pdf_only_report() -> Report:
    """Only a PDF input: no text artifact, so no columnKind."""
    full = pdf_report()
    pdf_input = tuple(a for a in full.manifest.inputs if a.format is InputFormat.PDF)
    issues = tuple(i for i in full.result.issues if i.location is not None and i.location.path == "paper.pdf")
    return _report(pdf_input, full.result.records, issues)


def empty_report() -> Report:
    art = InputArtifact(
        artifact_id=BIB_ID, path="refs.bib", format=InputFormat.BIBTEX, role=InputRole.BIBLIOGRAPHY, size=400
    )
    return _report((art,), (), (), command="verify")
