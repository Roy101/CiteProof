"""Self-contained static HTML report, rendered with the same Jinja2 templates and CSS as the web UI.

The report is a single file: the stylesheet is embedded in a ``<style>`` element, nothing is
loaded from the network, and no script is needed to read it (collapsible parts use native
``<details>``). A ``Content-Security-Policy`` meta element allows exactly that embedded
stylesheet (by its SHA-256) and nothing else, so a browser cannot fetch external resources
even if a value in the report looked like a URL.

Rendering is pure: :func:`render_html` takes a :class:`~citeproof.model.manifest.Report`, a
``jinja2.Environment`` whose loader reaches the package templates (built by
``citeproof.adapters.templates``) and the stylesheet text, and returns bytes. Every collection
handed to the templates is a tuple in an explicit, total order, so equal reports give
byte-identical HTML. Volatile manifest fields (start and finish times) and private fields
(the host name) are never shown.

The template filters live in :data:`FILTERS`; the web UI registers the same mapping.
"""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from jinja2 import Environment, StrictUndefined
from markupsafe import Markup

from citeproof.branding import tagline_html
from citeproof.core.diagnostics import TEMPLATES as DIAGNOSTIC_TEMPLATES
from citeproof.core.diagnostics import UNREADABLE_CODES
from citeproof.core.diagnostics import render as render_diagnostic
from citeproof.model.correction import Correction
from citeproof.model.duplicates import DuplicateGroup, GroupMember, KeyMigration, KeyRename, RelatedLink
from citeproof.model.enums import (
    BaselineState,
    Outcome,
    ReadTier,
    RecordSourceFormat,
    RelatedKind,
    RetractionStatus,
    RuleCategory,
    Severity,
    SuppressionStatus,
    Verdict,
)
from citeproof.model.fields import Diagnostic
from citeproof.model.issue import Issue, issue_sort_key
from citeproof.model.links import RecordLink
from citeproof.model.location import SourceLocation
from citeproof.model.manifest import Report
from citeproof.model.metrics import MetricDefinition, MetricValue, RuleApplicability
from citeproof.model.record import BibRecord
from citeproof.model.render import RenderResult, StyleComparison
from citeproof.model.rules import RuleDescriptor
from citeproof.model.suggestion import ManuscriptSuggestion
from citeproof.model.verdict import VerificationResult
from citeproof.report.build_info import GENERATOR_ID
from citeproof.report.labels import VERDICT_LABEL
from citeproof.report.reflist_exports import ReferenceList, reference_lists
from citeproof.report.textsafe import escape_controls

__all__ = [
    "ERROR_FINDING_RULE",
    "FILTERS",
    "FINDING_PHRASES",
    "GENERATOR_ID",
    "KEY_FINDINGS",
    "NOT_CHECKED_WITH_NO_DOI",
    "NOT_CHECKED_WITH_UNREADABLE",
    "NOT_VERIFIED_CODE",
    "REPORT_PRINT_TEMPLATE",
    "REPORT_TEMPLATE",
    "RETRACTION_TONE",
    "RULE_RETRACTED",
    "SEVERITY_TONE",
    "UNREADABLE_CODES",
    "VERDICT_LABEL",
    "VERDICT_ORDER",
    "VERDICT_TONE",
    "BoardRow",
    "FindingRow",
    "FindingsFold",
    "Headline",
    "PublicationRow",
    "RecordRef",
    "ReportView",
    "anchor_id",
    "board_rows",
    "build_view",
    "collapse_findings",
    "fold_findings",
    "format_location",
    "group_publications",
    "headline",
    "primary_action",
    "record_label",
    "render_html",
    "report_stylesheet",
    "stylesheet_csp",
]

#: Template rendered by :func:`render_html` (relative to the package template directory).
REPORT_TEMPLATE: Final[str] = "report/report.html.j2"

#: Print rules of the report (relative to the package template directory). They are appended
#: to the shared stylesheet in the report's one ``<style>`` element (and its CSP hash).
REPORT_PRINT_TEMPLATE: Final[str] = "report/print.css.j2"

#: Verdicts in the order the summary lists them: most serious first.
VERDICT_ORDER: Final[tuple[Verdict, ...]] = (
    Verdict.LIKELY_FABRICATED,
    Verdict.ID_POINTS_ELSEWHERE,
    Verdict.IDENTIFIER_CONFLICT,
    Verdict.HYBRID_SUSPECTED,
    Verdict.AMBIGUOUS,
    Verdict.METADATA_MISMATCH,
    Verdict.VERIFIED_WITH_CORRECTIONS,
    Verdict.VERIFIED,
    Verdict.UNVERIFIED,
    Verdict.UNRESOLVED,
    Verdict.NOT_CHECKED,
)

#: Colour tone of each verdict (ARCHITECTURE.md section 19). Always shown next to the label.
VERDICT_TONE: Final[Mapping[Verdict, str]] = {
    Verdict.LIKELY_FABRICATED: "error",
    Verdict.ID_POINTS_ELSEWHERE: "error",
    Verdict.IDENTIFIER_CONFLICT: "warning",
    Verdict.HYBRID_SUSPECTED: "warning",
    Verdict.AMBIGUOUS: "warning",
    Verdict.METADATA_MISMATCH: "warning",
    Verdict.VERIFIED_WITH_CORRECTIONS: "verified",
    Verdict.VERIFIED: "verified",
    Verdict.UNVERIFIED: "neutral",
    Verdict.UNRESOLVED: "neutral",
    Verdict.NOT_CHECKED: "neutral",
}


#: One-line meaning of each verdict (ARCHITECTURE.md section 5.7), shown in the summary legend.
VERDICT_MEANING: Final[Mapping[Verdict, str]] = {
    Verdict.LIKELY_FABRICATED: "No candidate anywhere, enough registries answered, and strong signals from "
    "at least two independent groups.",
    Verdict.ID_POINTS_ELSEWHERE: "An identifier resolves, but to a work that fails the identity checks.",
    Verdict.IDENTIFIER_CONFLICT: "Two identifiers of the entry resolve to conflicting works.",
    Verdict.HYBRID_SUSPECTED: "The fields match two different works.",
    Verdict.AMBIGUOUS: "Two different works match equally well.",
    Verdict.METADATA_MISMATCH: "The work was found, but an identity-relevant field differs.",
    Verdict.VERIFIED_WITH_CORRECTIONS: "The work was found; some fields can be corrected from the evidence.",
    Verdict.VERIFIED: "The work was found and every compared field agrees.",
    Verdict.UNVERIFIED: "Could not be confirmed in the reachable registries; this is not evidence of "
    "fabrication.",
    Verdict.UNRESOLVED: "Not enough registries could be reached to decide.",
    Verdict.NOT_CHECKED: "No registry answered.",
}
#: The meaning of "Not checked" in a run with references of a list that could not be read.
NOT_CHECKED_WITH_UNREADABLE: Final = (
    "Not looked up: no registry answered, or the reference could not be read."
)
#: The same, in a run with references of a list checked by DOI only that have no DOI.
NOT_CHECKED_WITH_NO_DOI: Final = (
    "Not looked up: no registry answered, the reference could not be read, or it has no DOI in "
    "a list checked by DOI only."
)

SEVERITY_TONE: Final[Mapping[Severity, str]] = {
    Severity.ERROR: "error",
    Severity.WARNING: "warning",
    Severity.INFO: "info",
    Severity.OFF: "neutral",
}

SEVERITY_LABEL: Final[Mapping[Severity, str]] = {
    Severity.ERROR: "Error",
    Severity.WARNING: "Warning",
    Severity.INFO: "Info",
    Severity.OFF: "Off",
}

#: Severities counted in the summary, most serious first.
COUNTED_SEVERITIES: Final[tuple[Severity, ...]] = (Severity.ERROR, Severity.WARNING, Severity.INFO)

RETRACTION_TONE: Final[Mapping[RetractionStatus, str]] = {
    RetractionStatus.RETRACTED: "error",
    RetractionStatus.PARTIALLY_RETRACTED: "error",
    RetractionStatus.WITHDRAWN: "error",
    RetractionStatus.REMOVED: "error",
    RetractionStatus.EXPRESSION_OF_CONCERN: "warning",
    RetractionStatus.AMBIGUOUS: "warning",
    RetractionStatus.CORRECTED: "info",
    RetractionStatus.REINSTATED: "info",
    RetractionStatus.NONE_FOUND: "neutral",
    RetractionStatus.NOT_CHECKED: "neutral",
}

RETRACTION_LABEL: Final[Mapping[RetractionStatus, str]] = {
    RetractionStatus.RETRACTED: "Retracted",
    RetractionStatus.PARTIALLY_RETRACTED: "Partially retracted",
    RetractionStatus.WITHDRAWN: "Withdrawn",
    RetractionStatus.REMOVED: "Removed",
    RetractionStatus.EXPRESSION_OF_CONCERN: "Expression of concern",
    RetractionStatus.AMBIGUOUS: "Ambiguous",
    RetractionStatus.CORRECTED: "Corrected",
    RetractionStatus.REINSTATED: "Reinstated",
    RetractionStatus.NONE_FOUND: "None found",
    RetractionStatus.NOT_CHECKED: "Not checked",
}

CATEGORY_LABEL: Final[Mapping[RuleCategory, str]] = {
    RuleCategory.SYNTAX: "BibTeX syntax",
    RuleCategory.INTEGRITY: "Reference integrity",
    RuleCategory.METADATA: "Metadata accuracy",
    RuleCategory.DUPLICATES: "Duplicate publications",
    RuleCategory.CONSISTENCY: "Citation consistency",
    RuleCategory.STYLE: "Style compliance",
    RuleCategory.STATUS: "Publication status",
    RuleCategory.COVERAGE: "Manuscript coverage",
    RuleCategory.EXTRACTION: "Extraction uncertainty",
    RuleCategory.ENGINE: "Tool diagnostics",
}

RELATED_LABEL: Final[Mapping[RelatedKind, str]] = {
    RelatedKind.PREPRINT_OF: "is a preprint of",
    RelatedKind.EXTENDED_VERSION: "is an extended version of",
    RelatedKind.ERRATUM: "is an erratum to",
    RelatedKind.RETRACTION_NOTICE: "is a retraction notice for",
    RelatedKind.OTHER_VERSION: "is another version of",
}

BASELINE_ORDER: Final[tuple[BaselineState, ...]] = (
    BaselineState.NEW,
    BaselineState.UPDATED,
    BaselineState.UNCHANGED,
    BaselineState.ABSENT,
)

BASELINE_LABEL: Final[Mapping[BaselineState, str]] = {
    BaselineState.NEW: "New",
    BaselineState.UPDATED: "Updated",
    BaselineState.UNCHANGED: "Unchanged",
    BaselineState.ABSENT: "Absent (fixed since the baseline)",
}

#: How each kind of record is named in the References table, with its order of precedence:
#: a .bib entry represents its publication, then a .bbl or LaTeX bibliography item, then a
#: reference printed in a PDF.
SOURCE_TAG: Final[Mapping[RecordSourceFormat, tuple[int, str, str, str]]] = {
    RecordSourceFormat.BIBTEX_ENTRY: (0, ".bib", ".bib entry", ".bib entries"),
    RecordSourceFormat.BIBLATEX_ENTRY: (0, ".bib", ".bib entry", ".bib entries"),
    RecordSourceFormat.BBL_BIBITEM: (1, ".bbl", ".bbl item", ".bbl items"),
    RecordSourceFormat.BIBLATEX_BBL_ENTRY: (1, ".bbl", ".bbl item", ".bbl items"),
    RecordSourceFormat.LATEX_THEBIBLIOGRAPHY: (
        1,
        ".tex",
        "LaTeX bibliography item",
        "LaTeX bibliography items",
    ),
    RecordSourceFormat.PDF_REFERENCE: (2, "PDF", "PDF reference", "PDF references"),
    RecordSourceFormat.TEXT_REFERENCE: (2, "List", "listed reference", "listed references"),
}

#: Retraction states counted as "retracted or withdrawn" among the key findings.
RETRACTED_STATES: Final[frozenset[RetractionStatus]] = frozenset(
    {
        RetractionStatus.RETRACTED,
        RetractionStatus.PARTIALLY_RETRACTED,
        RetractionStatus.WITHDRAWN,
        RetractionStatus.REMOVED,
    }
)

#: Rule ids of the manuscript coverage findings shown first in the summary.
RULE_CITED_MISSING: Final[str] = "CP-COV-001"
RULE_UNCITED: Final[str] = "CP-COV-002"

#: Codes of the summary findings that matter most, in display order.
KEY_FINDINGS: Final[tuple[str, ...]] = (
    "likely_fabricated",
    "id_points_elsewhere",
    "retracted",
    "cited_missing",
    "uncited",
)

#: How the compact summary line names a finding with nothing found: an adjective for
#: "No ... references" (None when the finding is not about references) and a noun phrase.
FINDING_PHRASES: Final[Mapping[str, tuple[str | None, str]]] = {
    "likely_fabricated": ("likely fabricated", "likely fabricated references"),
    "id_points_elsewhere": ("identifier-elsewhere", "identifiers that point elsewhere"),
    "retracted": ("retracted", "retracted or withdrawn works"),
    "cited_missing": (None, "cited keys missing from the bibliography"),
    "uncited": ("uncited", "uncited entries"),
    "identifier_conflict": ("identifier-conflict", "identifier conflicts"),
    "hybrid_suspected": ("suspected hybrid", "suspected hybrids"),
    "ambiguous": ("ambiguous", "ambiguous matches"),
    "metadata_mismatch": ("metadata-mismatch", "metadata mismatches"),
    "expression_of_concern": ("expression-of-concern", "expressions of concern"),
    "duplicates": (None, "duplicate entries"),
}

# Longest short title shown in a record label (characters, cut at a word boundary).
_SHORT_TITLE_CHARS: Final[int] = 48

_ANCHOR_SAFE: Final[frozenset[str]] = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)

# Templates compiled per render: the report page, its sections and the shared macros.
_TEMPLATE_CACHE_SIZE: Final[int] = 64

# C0 controls other than tab, line feed and carriage return are not allowed in HTML text.
_CONTROL_TABLE: Final[dict[int, str]] = {
    code: "\ufffd" for code in (*range(0, 9), 11, 12, *range(14, 32), 127)
}


# ----------------------------------------------------------------------------- filters
def anchor_id(prefix: str, value: str) -> str:
    """A valid, readable HTML id: ``prefix-value`` with every other character turned into '-'."""
    safe = "".join(ch if ch in _ANCHOR_SAFE else "-" for ch in value)
    return f"{prefix}-{safe}"


def _anchor_filter(value: str, prefix: str) -> str:
    """Template form of :func:`anchor_id`: ``value | anchor("ref")``."""
    return anchor_id(prefix, value)


#: The folder that keeps the files of one web upload apart (``uploads/<id>/``).
_UPLOAD_PREFIX: Final = re.compile(r"^uploads/[0-9a-f]{8,64}/")


def display_path(value: str | None) -> str:
    """A stored input path as the user knows it: the folder that keeps the files of one upload
    apart is left out (``uploads/8e81ab0a66fd3f99/refs.bib`` is shown as ``refs.bib``). Any other
    path is returned unchanged; the manifest keeps the full path and the SHA-256 of every input."""
    if not value:
        return ""
    return _UPLOAD_PREFIX.sub("", value)


def format_location(loc: SourceLocation | None) -> str:
    """``refs.bib:12:3``, ``paper.pdf, p. 4 (printed iv)`` or the logical location."""
    if loc is None:
        return ""
    parts: list[str] = []
    if loc.path:
        text = display_path(loc.path)
        if loc.line is not None:
            text += f":{loc.line}"
            if loc.column is not None:
                text += f":{loc.column}"
        parts.append(text)
    if loc.pdf_page is not None:
        page = f"p. {loc.pdf_page}"
        if loc.page_label and loc.page_label != str(loc.pdf_page):
            page += f" (printed {loc.page_label})"
        parts.append(page)
    if not parts and loc.logical:
        parts.append(loc.logical)
    return ", ".join(parts)


def _verdict_tone(value: Verdict) -> str:
    return VERDICT_TONE.get(value, "neutral")


def _verdict_label(value: Verdict) -> str:
    return VERDICT_LABEL.get(value, value.value)


def _severity_tone(value: Severity) -> str:
    return SEVERITY_TONE.get(value, "neutral")


def _severity_label(value: Severity) -> str:
    return SEVERITY_LABEL.get(value, value.value)


def _retraction_tone(value: RetractionStatus) -> str:
    return RETRACTION_TONE.get(value, "neutral")


def _retraction_label(value: RetractionStatus) -> str:
    return RETRACTION_LABEL.get(value, value.value)


def _category_label(value: RuleCategory) -> str:
    return CATEGORY_LABEL.get(value, value.value)


def _related_label(value: RelatedKind) -> str:
    return RELATED_LABEL.get(value, value.value)


def _baseline_label(value: BaselineState | None) -> str:
    return "" if value is None else BASELINE_LABEL.get(value, value.value)


def _humanize(value: object) -> str:
    """``not_found`` -> ``not found``; enum members use their value."""
    text = value.value if hasattr(value, "value") else str(value)
    return str(text).replace("_", " ")


def diagnostic_message(d: Diagnostic) -> str:
    """The fixed template message of a diagnostic; codes without a template show their arguments."""
    if d.code in DIAGNOSTIC_TEMPLATES:
        return render_diagnostic(d)
    args = ", ".join(f"{name}={d.args[name]}" for name in sorted(d.args))
    return f"{d.code}({args})" if args else d.code


def field_text(value: str | None) -> str:
    """A BibTeX field value for display: one pair of outer delimiting braces or quotes is
    removed when it encloses the whole value (``{10.1109/x}`` is shown as ``10.1109/x``);
    inner braces, which protect capitalization, are kept."""
    if value is None:
        return ""
    text = value.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return text[1:-1]
    if len(text) >= 2 and text[0] == "{" and text[-1] == "}":
        depth = 0
        for i, ch in enumerate(text):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0 and i != len(text) - 1:
                    return text  # the first brace closes before the end: {A} and {B}
        return text[1:-1]
    return text


def field_texts(before: str | None, after: str | None) -> tuple[str | None, str | None]:
    """``before`` and ``after`` of a change for display with :func:`field_text`, unless that
    would make them look equal (a change of the braces themselves is shown as written)."""
    shown = (
        None if before is None else field_text(before),
        None if after is None else field_text(after),
    )
    if before is not None and after is not None and shown[0] == shown[1]:
        return before, after
    return shown


#: Jinja filters used by the report templates (the web UI registers the same mapping).
FILTERS: Final[Mapping[str, Callable[..., Any]]] = {
    "anchor": _anchor_filter,
    "baseline_label": _baseline_label,
    "category_label": _category_label,
    # the static report shows every text with controls as codes (_clean_text), data included
    "data_text": lambda value: "" if value is None else value,
    "diagnostic_message": diagnostic_message,
    "display_path": display_path,
    "field_text": field_text,
    "field_texts": field_texts,
    "humanize": _humanize,
    "location": format_location,
    "related_label": _related_label,
    "retraction_label": _retraction_label,
    "retraction_tone": _retraction_tone,
    "severity_label": _severity_label,
    "severity_tone": _severity_tone,
    "verdict_label": _verdict_label,
    "verdict_tone": _verdict_tone,
}


# ----------------------------------------------------------------------------- view model
@dataclass(frozen=True, slots=True)
class RecordRef:
    """How a template links to a record or duplicate group: ``href`` is None when not linkable.

    ``label`` is a citation key (shown in monospace, ``mono``) or, for records without a key
    such as PDF references, a readable "first author, year, short title" label; then
    ``secondary`` carries the record's stable key, shown after it in monospace.
    """

    label: str
    href: str | None
    secondary: str | None = None
    mono: bool = True


@dataclass(frozen=True, slots=True)
class NavItem:
    anchor: str
    title: str
    count: int | None


@dataclass(frozen=True, slots=True)
class IssueRow:
    issue: Issue
    ref: RecordRef | None
    location: str
    suppressed: bool


@dataclass(frozen=True, slots=True)
class RecordRow:
    record: BibRecord
    ref: RecordRef
    anchor: str
    source: str
    location: str
    verification: VerificationResult | None
    issues: tuple[IssueRow, ...]
    severity_counts: tuple[int, int, int]
    found: int
    not_found: int
    unavailable: int
    corrections: tuple[Correction, ...]
    review_reasons: tuple[str, ...]
    citation_count: int
    fields: tuple[tuple[str, str], ...]
    inherited: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class CountRow:
    label: str
    tone: str
    code: str
    count: int
    publications: int | None = None


@dataclass(frozen=True, slots=True)
class PublicationMember:
    """One record of a publication: its row, its source tag and other publications sharing it."""

    row: RecordRow
    tag: str
    source: str
    shared_with: tuple[RecordRef, ...]


@dataclass(frozen=True, slots=True)
class PublicationRow:
    """One publication: a primary record and the records aligned with it (primary first).

    ``verdict`` and ``retraction`` are the most serious among the members; ``verdicts_differ``
    is True when the members' verdicts are not all the same.
    """

    primary: RecordRow
    ref: RecordRef
    members: tuple[PublicationMember, ...]
    sources: str
    verdict: Verdict | None
    verdicts_differ: bool
    retraction: RetractionStatus | None
    severity_counts: tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class FindingRow:
    """One line of the summary findings: what, how many and which publications or keys."""

    code: str
    label: str
    tone: str
    count: int
    unit: str
    explanation: str
    items: tuple[RecordRef, ...]
    stage: str
    #: findings of this kind that were suppressed (counted apart, never as "none")
    suppressed: int = 0


@dataclass(frozen=True, slots=True)
class CategoryRow:
    category: RuleCategory
    counts: tuple[int, ...]
    suppressed: int
    total: int


@dataclass(frozen=True, slots=True)
class CorrectionRow:
    correction: Correction
    ref: RecordRef
    anchor: str


@dataclass(frozen=True, slots=True)
class MemberRow:
    member: GroupMember
    ref: RecordRef
    canonical: bool


@dataclass(frozen=True, slots=True)
class PairRow:
    a: RecordRef
    b: RecordRef
    decision: Any


@dataclass(frozen=True, slots=True)
class GroupView:
    group: DuplicateGroup
    anchor: str
    title: str
    members: tuple[MemberRow, ...]
    pairs: tuple[PairRow, ...]
    canonical: RecordRef


@dataclass(frozen=True, slots=True)
class RelatedRow:
    link: RelatedLink
    a: RecordRef
    b: RecordRef


@dataclass(frozen=True, slots=True)
class RenameRow:
    rename: KeyRename
    ref: RecordRef


@dataclass(frozen=True, slots=True)
class MigrationRow:
    migration: KeyMigration
    ref: RecordRef
    group: RecordRef


@dataclass(frozen=True, slots=True)
class CitationRow:
    citation: Any
    location: str
    targets: tuple[RecordRef, ...]


@dataclass(frozen=True, slots=True)
class LinkRow:
    link: RecordLink
    left: RecordRef
    right: RecordRef


@dataclass(frozen=True, slots=True)
class RenderRow:
    render: RenderResult
    entries: int
    findings: int


@dataclass(frozen=True, slots=True)
class ComparisonRow:
    comparison: StyleComparison
    expected: RecordRef
    actual: RecordRef


@dataclass(frozen=True, slots=True)
class MetricRow:
    metric: MetricValue
    name: str
    measurement: str
    breakdown: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class RuleRow:
    rule_id: str
    descriptor: RuleDescriptor | None
    applicability: RuleApplicability | None
    issues: int


@dataclass(frozen=True, slots=True)
class SuggestionRow:
    suggestion: ManuscriptSuggestion
    ref: RecordRef | None
    location: str


@dataclass(frozen=True, slots=True)
class DiagnosticRow:
    diagnostic: Diagnostic
    message: str
    location: str


@dataclass(frozen=True, slots=True)
class ReviewRow:
    ref: RecordRef
    reasons: tuple[str, ...]
    record_id: str = ""


@dataclass(frozen=True, slots=True)
class ReportView:
    """Everything the report templates read, in display order."""

    report: Report
    title: str
    stages: tuple[str, ...]
    nav: tuple[NavItem, ...]
    records: tuple[RecordRow, ...]
    publications: tuple[PublicationRow, ...]
    record_sources: tuple[tuple[str, int], ...]
    key_findings: tuple[FindingRow, ...]
    other_findings: tuple[FindingRow, ...]
    verdict_rows: tuple[CountRow, ...]
    not_verified: int
    #: (label, tone, meaning, verdict code) of every verdict, in :data:`VERDICT_ORDER`
    verdict_meanings: tuple[tuple[str, str, str, str], ...]
    severities: tuple[Severity, ...]
    severity_totals: tuple[int, ...]
    category_rows: tuple[CategoryRow, ...]
    suppressed_total: int
    baseline_rows: tuple[CountRow, ...]
    issues: tuple[IssueRow, ...]
    corrections: tuple[CorrectionRow, ...]
    review: tuple[ReviewRow, ...]
    groups: tuple[GroupView, ...]
    related: tuple[RelatedRow, ...]
    renames: tuple[RenameRow, ...]
    migrations: tuple[MigrationRow, ...]
    citations: tuple[CitationRow, ...]
    links: tuple[LinkRow, ...]
    renders: tuple[RenderRow, ...]
    comparisons: tuple[ComparisonRow, ...]
    metrics: tuple[MetricRow, ...]
    rules: tuple[RuleRow, ...]
    suggestions: tuple[SuggestionRow, ...]
    diagnostics: tuple[DiagnosticRow, ...]
    packages: tuple[tuple[str, str], ...]
    plugins: tuple[tuple[str, str], ...]
    data_hashes: tuple[tuple[str, str], ...]
    datasets: tuple[tuple[str, str], ...]
    #: Diagnostics that mean part of an input could not be read (shown in the summary).
    input_problems: tuple[DiagnosticRow, ...] = ()
    #: The numbers board of the static report (rows link within the file); see :func:`board_rows`.
    board: tuple[BoardRow, ...] = ()
    #: The board in words; see :func:`headline`.
    headline: Headline | None = None
    #: The one primary action of the report summary; see :func:`primary_action`.
    primary: BoardRow | None = None
    #: The plain-text reference lists of the run (pasted text, .txt, .docx, .odt), in path order.
    reference_lists: tuple[ReferenceList, ...] = ()
    #: References of those lists that could not be read (so were never looked up), and of
    #: them those of a list checked by DOI only that have no DOI.
    unreadable: int = 0
    no_doi: int = 0

    @property
    def board_title(self) -> str:
        """Title of the numbers board: the number of publications the rows add up to."""
        return _count(len(self.publications), "publication")

    def fold(self, rows: Sequence[FindingRow]) -> FindingsFold:
        """:func:`fold_findings` for this run's stages."""
        return fold_findings(rows, self.stages)

    def ran(self, stage: str) -> bool:
        """True when the run executed ``stage`` (sections of stages that did not run say so)."""
        return stage in self.stages

    def split_findings(self, rows: Sequence[FindingRow]) -> tuple[tuple[FindingRow, ...], str, str, str]:
        """:func:`collapse_findings` for this run's stages."""
        return collapse_findings(rows, self.stages)


def _input_problems(rows: Sequence[DiagnosticRow]) -> tuple[DiagnosticRow, ...]:
    """The diagnostics that mean part of an input could not be read, in result order; an
    unbalanced-brace message at the place of a failed block is left out (the block says it)."""
    failed = {r.location for r in rows if r.diagnostic.code == "bib.block_failed" and r.location}
    return tuple(
        r
        for r in rows
        if r.diagnostic.code in UNREADABLE_CODES
        and not (r.diagnostic.code == "bib.unbalanced_braces" and r.location in failed)
    )


def _join_or(words: Sequence[str]) -> str:
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " or " + words[-1]


def collapse_findings(
    rows: Sequence[FindingRow], stages: Sequence[str]
) -> tuple[tuple[FindingRow, ...], str, str, str]:
    """Split summary findings into the rows worth a line of their own and two compact sentences.

    Returns ``(rows with something found, "No ..." sentence for the findings with a count of 0
    (followed by "Only suppressed findings: ..." for those whose findings were all suppressed,
    which are never called "none"), "Not checked ..." sentence for findings whose stage did not
    run, codes of every collapsed finding separated by spaces)``. The order of ``rows`` is kept
    everywhere, so the output is deterministic; a sentence is empty when it would name nothing.
    """
    shown: list[FindingRow] = []
    adjectives: list[str] = []
    nouns: list[str] = []
    unchecked: list[str] = []
    held: list[str] = []
    codes: list[str] = []
    for row in rows:
        adjective, noun = FINDING_PHRASES.get(row.code, (None, row.label.lower()))
        if row.stage not in stages:
            unchecked.append(noun)
            codes.append(row.code)
        elif row.count == 0 and row.suppressed:
            codes.append(row.code)
            held.append(f"{noun} ({row.suppressed})")
        elif row.count == 0:
            codes.append(row.code)
            if adjective is not None:
                adjectives.append(adjective)
            else:
                nouns.append(noun)
        else:
            shown.append(row)
    clauses = ([f"no {_join_or(adjectives)} references"] if adjectives else []) + [f"no {n}" for n in nouns]
    none_text = "; ".join(clauses)
    if none_text:
        none_text = none_text[0].upper() + none_text[1:] + "."
    if held:
        held_text = f"Only suppressed findings: {', '.join(held)}."
        none_text = f"{none_text} {held_text}" if none_text else held_text
    unchecked_text = f"Not checked by this command: {', '.join(unchecked)}." if unchecked else ""
    return tuple(shown), none_text, unchecked_text, " ".join(codes)


# ----------------------------------------------------------------------------- overview
#: Code of the publications without a verification result (a board row of its own).
NOT_VERIFIED_CODE: Final[str] = "NONE"

#: Verdicts that ask for a closer look (the warning group of the sentence).
_CLOSER_LOOK: Final[frozenset[Verdict]] = frozenset(
    {Verdict.IDENTIFIER_CONFLICT, Verdict.HYBRID_SUSPECTED, Verdict.AMBIGUOUS, Verdict.METADATA_MISMATCH}
)


def _count(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _meaning(verdict: Verdict, unreadable: int, no_doi: int = 0) -> str:
    """The meaning of ``verdict`` in the legend of a run (module constants)."""
    if verdict is Verdict.NOT_CHECKED and no_doi:
        return NOT_CHECKED_WITH_NO_DOI
    if verdict is Verdict.NOT_CHECKED and unreadable:
        return NOT_CHECKED_WITH_UNREADABLE
    return VERDICT_MEANING[verdict]


def _verb(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


#: Text of the primary action a board row asks for; ``n`` is the number of publications.
_ACTION: Final[Mapping[Verdict, Callable[[int], str]]] = {
    Verdict.LIKELY_FABRICATED: lambda n: f"Review {_count(n, 'likely fabricated reference')}",
    Verdict.ID_POINTS_ELSEWHERE: lambda n: (
        f"Review {_count(n, 'reference')} whose identifier points elsewhere"
    ),
    Verdict.IDENTIFIER_CONFLICT: lambda n: f"Review {_count(n, 'identifier conflict')}",
    Verdict.HYBRID_SUSPECTED: lambda n: f"Review {_count(n, 'suspected hybrid reference')}",
    Verdict.AMBIGUOUS: lambda n: f"Review {_count(n, 'ambiguous reference')}",
    Verdict.METADATA_MISMATCH: lambda n: f"Review {_count(n, 'metadata mismatch', 'metadata mismatches')}",
    Verdict.VERIFIED_WITH_CORRECTIONS: lambda n: f"Review the corrections of {_count(n, 'reference')}",
}


def _board_kind(verdict: Verdict | None) -> str:
    """Kind of a board row: error (the one solid field), warning (a thin amber band), fix
    (verified, corrections waiting), ok (verified) or neutral."""
    if verdict is Verdict.VERIFIED_WITH_CORRECTIONS:
        return "fix"
    if verdict is Verdict.VERIFIED:
        return "ok"
    if verdict is None:
        return "neutral"
    tone = VERDICT_TONE[verdict]
    return tone if tone in ("error", "warning") else "neutral"


@dataclass(frozen=True, slots=True)
class BoardRow:
    """One row of the numbers board: the publications whose most serious verdict is ``code``
    (a verdict value, or :data:`NOT_VERIFIED_CODE`), where the row links to, an optional
    secondary line and the text of the primary action the row would ask for."""

    kind: str
    code: str
    label: str
    count: int
    href: str
    note: str | None = None
    action: str | None = None


def board_rows(
    publications: Sequence[PublicationRow], href_for: Callable[[str], str]
) -> tuple[BoardRow, ...]:
    """The numbers board, most serious first: one row per verdict that publications have, and
    one for the publications without a verification result. ``href_for`` maps a row's code to
    its link. The counts partition the publications: they add up to ``len(publications)``."""
    by_verdict: dict[Verdict | None, list[PublicationRow]] = {}
    for pub in publications:
        by_verdict.setdefault(pub.verdict, []).append(pub)
    rows: list[BoardRow] = []
    for verdict in (*VERDICT_ORDER, None):
        pubs = by_verdict.get(verdict, [])
        if not pubs:
            continue
        code = verdict.value if verdict is not None else NOT_VERIFIED_CODE
        note = None
        if verdict is Verdict.VERIFIED_WITH_CORRECTIONS:
            changes = sum(len(c.diffs) for p in pubs for m in p.members for c in m.row.corrections)
            if changes:
                note = _count(changes, "proposed field change")
        rows.append(
            BoardRow(
                kind=_board_kind(verdict),
                code=code,
                label=VERDICT_LABEL[verdict] if verdict is not None else "Not verified",
                count=len(pubs),
                href=href_for(code),
                note=note,
                action=_ACTION[verdict](len(pubs)) if verdict is not None and verdict in _ACTION else None,
            )
        )
    return tuple(rows)


@dataclass(frozen=True, slots=True)
class Headline:
    """The board in words. ``key`` is the first sentence (the worst finding); ``tone`` is ``error``
    (a reference looks fabricated, or issues of error severity lead: a small red marker,
    like the Error chips), ``warning`` (another error leads: a small amber marker), ``calm``
    or empty (no marker); the text itself is always ink. ``rest`` says the other figures.
    ``parts`` holds the figure of every group of publications the sentence names, in the
    order named; they add up to the number of publications. ``alerts`` holds the figures of
    the error findings outside the board that the sentence also names (retracted works,
    cited keys missing from the bibliography, issues of error severity); they count other
    things and are not part of that sum."""

    key: str
    tone: str
    rest: str
    parts: tuple[tuple[str, int], ...]
    alerts: tuple[tuple[str, int], ...] = ()


#: The sentence's groups of board rows, in the order they are named.
_GROUP_OF: Final[Mapping[str, str]] = {
    Verdict.LIKELY_FABRICATED.value: "fabricated",
    Verdict.ID_POINTS_ELSEWHERE.value: "elsewhere",
    **{v.value: "closer" for v in _CLOSER_LOOK},
    Verdict.VERIFIED_WITH_CORRECTIONS.value: "correctable",
    Verdict.VERIFIED.value: "verified",
    Verdict.UNVERIFIED.value: "not_found",
    Verdict.UNRESOLVED.value: "unresolved",
    Verdict.NOT_CHECKED.value: "no_answer",
    NOT_VERIFIED_CODE: "not_verified",
}

#: The status clauses of the sentence, in order: ``(group, template(n, subject))``.
_STATUS: Final[tuple[tuple[str, Callable[[int, str], str]], ...]] = (
    ("verified", lambda n, who: f"{who} {_verb(n, 'is', 'are')} verified"),
    (
        "not_found",
        lambda n, who: (
            f"{who} could not be confirmed in the reachable registries, which is not evidence of fabrication"
        ),
    ),
    ("unresolved", lambda n, who: f"{who} could not be decided because too few registries answered"),
    ("no_answer", lambda n, who: f"{who} got no answer from any registry"),
    (
        "unreadable",
        lambda n, who: f"{who} could not be read, so {_verb(n, 'it was', 'they were')} not looked up",
    ),
    (
        "no_doi",
        lambda n, who: (
            f"{who} {_verb(n, 'has', 'have')} no DOI, so {_verb(n, 'it was', 'they were')} not looked up"
        ),
    ),
    ("not_verified", lambda n, who: f"{who} {_verb(n, 'was', 'were')} not verified by this command"),
)

#: Rule ids behind the error findings that are not verdicts (the web overview links to the
#: issues of the rule).
RULE_RETRACTED: Final[str] = "CP-STAT-001"
ERROR_FINDING_RULE: Final[Mapping[str, str]] = {
    "retracted": RULE_RETRACTED,
    "cited_missing": RULE_CITED_MISSING,
}

#: The error findings that are not verdicts, in the order the sentence names them: their clause
#: in the sentence and the text of the primary action they ask for (``n`` is the count).
_ERROR_FINDINGS: Final[tuple[tuple[str, Callable[[int], str], Callable[[int], str]], ...]] = (
    (
        "retracted",
        lambda n: f"{_count(n, 'cited work')} {_verb(n, 'has', 'have')} been retracted or withdrawn",
        lambda n: f"Review {_count(n, 'retracted reference')}",
    ),
    (
        "cited_missing",
        lambda n: f"{_count(n, 'cited key')} {_verb(n, 'is', 'are')} missing from the bibliography",
        lambda n: f"Review {_count(n, 'cited key')} missing from the bibliography",
    ),
)


def _sentence(clauses: Sequence[str], joiner: str) -> str:
    if not clauses:
        return ""
    text = joiner.join(clauses)
    return text[0].upper() + text[1:] + "."


def _listing(clauses: Sequence[str]) -> str:
    """``a``, ``a and b``, ``a, b and c``, as a sentence."""
    if len(clauses) <= 2:
        return _sentence(clauses, " and ")
    return _sentence([", ".join(clauses[:-1]), clauses[-1]], " and ")


def _error_counts(findings: Sequence[FindingRow]) -> dict[str, int]:
    """Counts of the error findings that are not verdicts, by code."""
    wanted = {code for code, _clause, _action in _ERROR_FINDINGS}
    return {f.code: f.count for f in findings if f.code in wanted and f.count}


def headline(
    rows: Sequence[BoardRow],
    total: int,
    findings: Sequence[FindingRow] = (),
    errors: int = 0,
    unreadable: int = 0,
    no_doi: int = 0,
) -> Headline:
    """The sentence beside the board, built from its rows by fixed templates.

    ``findings`` are the summary findings of the run (only the error findings that are not
    verdicts are read: retracted works and cited keys missing from the bibliography) and
    ``errors`` the number of active issues of error severity. Those findings lead when no error
    verdict does, and are otherwise said after the problems; issues of error severity lead
    when nothing else does. The calm, green sentence is used only when the run has none of
    them."""
    if total == 0:
        return Headline("This run has no references.", "", "", ())
    groups = dict.fromkeys(("fabricated", "elsewhere", "closer", "correctable"), 0)
    groups.update(dict.fromkeys((g for g, _ in _STATUS), 0))
    for row in rows:
        groups[_GROUP_OF.get(row.code, "not_verified")] += row.count
    # references of a pasted list that could not be read are "not checked" too, but were never
    # looked up: they are named apart from those no registry answered for
    # ... and those of a list checked by DOI only that have no DOI are named apart again
    moved = min(no_doi, unreadable, groups["no_answer"])
    groups["no_answer"] -= moved
    groups["no_doi"] += moved
    moved = min(unreadable - moved, groups["no_answer"])
    groups["no_answer"] -= moved
    groups["unreadable"] += moved
    parts: list[tuple[str, int]] = []
    alerts: list[tuple[str, int]] = []

    def take(group: str) -> int:
        n = groups[group]
        if n:
            parts.append((group, n))
        return n

    key = ""
    tone = ""
    key_clauses: list[str] = []
    n = take("fabricated")
    if n:
        key_clauses.append(f"{_count(n, 'reference')} {_verb(n, 'looks', 'look')} fabricated")
    n = take("elsewhere")
    if n:
        who = str(n) if key_clauses else _count(n, "reference")
        key_clauses.append(f"{who} {_verb(n, 'has', 'have')} an identifier that points to a different work")
    if key_clauses:
        # red only when a reference looks fabricated; an identifier that points elsewhere is amber
        key, tone = _listing(key_clauses), "error" if groups["fabricated"] else "warning"
    # retracted works and missing cited keys: the key when no verdict leads, otherwise their own
    # sentence after the problems, so the heading stays one short clause
    counts = _error_counts(findings)
    alert_clauses: list[str] = []
    for code, clause, _action in _ERROR_FINDINGS:
        n = counts.get(code, 0)
        if n:
            alerts.append((code, n))
            alert_clauses.append(clause(n))
    alert_text = _listing(alert_clauses)
    if alert_text and not key:
        key, tone, alert_text = alert_text, "warning", ""

    problems: list[str] = []
    n = take("closer")
    if n and key:
        problems.append(f"{n} more {_verb(n, 'needs', 'need')} a closer look")
    elif n:
        key = f"{_count(n, 'reference')} {_verb(n, 'needs', 'need')} a closer look."
    if not key and errors:
        alerts.append(("errors", errors))
        # red, like the Error chips of the issues it counts
        key, tone = (
            f"{_count(errors, 'issue')} of error severity {_verb(errors, 'needs', 'need')} attention.",
            "error",
        )
    n = take("correctable")
    if n:
        problems.append(f"{n} can be corrected from registry evidence")
    if not key and (groups["verified"] or groups["correctable"]):
        key, tone = "No reference looks fabricated or needs a closer look.", "calm"

    status: list[str] = []
    for group, template in _STATUS:
        n = take(group)
        if n:
            status.append(template(n, _count(n, "reference") if not key and not status else str(n)))
    if not key:
        # nothing looks wrong and nothing was verified: the first figure leads
        key, status = _sentence(status[:1], ""), status[1:]
    rest = " ".join(s for s in (_sentence(problems, ", and "), alert_text, _sentence(status, "; ")) if s)
    return Headline(key, tone, rest, tuple(parts), tuple(alerts))


def primary_action(
    rows: Sequence[BoardRow],
    errors: int,
    issues_href: str,
    findings: Sequence[FindingRow] = (),
    finding_href: Callable[[str], str] | None = None,
) -> BoardRow | None:
    """The one primary action, chosen by the worst finding: publications with an error verdict,
    then retracted works and cited keys missing from the bibliography (``finding_href`` maps
    their code to a link; without it they are skipped), then publications that need a closer
    look, then the other issues of error severity (``issues_href``), then publications with
    corrections waiting. ``None`` when there is nothing to act on."""
    for row in rows:
        if row.kind == "error" and row.count and row.action:
            return row
    if finding_href is not None:
        counts = _error_counts(findings)
        for code, _clause, action in _ERROR_FINDINGS:
            n = counts.get(code, 0)
            if n:
                label = next(f.label for f in findings if f.code == code)
                return BoardRow(
                    kind="error", code=code, label=label, count=n, href=finding_href(code), action=action(n)
                )
    for row in rows:
        if row.kind == "warning" and row.count and row.action:
            return row
    if errors:
        return BoardRow(
            kind="error",
            code="ISSUES",
            label="Errors",
            count=errors,
            href=issues_href,
            action=f"Review {_count(errors, 'issue')} of error severity",
        )
    for row in rows:
        if row.kind == "fix" and row.count and row.action:
            return row
    return None


@dataclass(frozen=True, slots=True)
class FindingsFold:
    """A findings table split for display: the rows with something found, the names of the
    findings with nothing found (one "None:" line), a sentence for findings that were only
    suppressed, one for findings whose stage did not run, and the codes of every folded row."""

    shown: tuple[FindingRow, ...]
    none_labels: tuple[str, ...]
    held_text: str
    unchecked_text: str
    folded: str


def fold_findings(rows: Sequence[FindingRow], stages: Sequence[str]) -> FindingsFold:
    """Fold the findings with nothing found into one line, in the order of ``rows``."""
    shown, _none_text, unchecked_text, folded = collapse_findings(rows, stages)
    none_labels: list[str] = []
    held: list[str] = []
    for row in rows:
        if row.stage not in stages or row.count:
            continue
        noun = FINDING_PHRASES.get(row.code, (None, row.label.lower()))[1]
        if row.suppressed:
            held.append(f"{noun} ({row.suppressed})")
        else:
            none_labels.append(noun)
    held_text = f"Only suppressed findings: {', '.join(held)}." if held else ""
    return FindingsFold(shown, tuple(none_labels), held_text, unchecked_text, folded)


def _report_board_href(code: str, has_corrections: bool) -> str:
    """Where a board row of the static report links to: the findings row of a problem verdict,
    the corrections section when the run proposed corrections, otherwise the references table."""
    if code == Verdict.VERIFIED_WITH_CORRECTIONS.value and has_corrections:
        return "#corrections"
    if code != NOT_VERIFIED_CODE and VERDICT_TONE[Verdict(code)] in ("error", "warning"):
        return "#" + anchor_id("finding", code.lower())
    return "#references"


def _is_suppressed(issue: Issue) -> bool:
    return bool(issue.suppressions) and any(
        s.status is SuppressionStatus.ACCEPTED for s in issue.suppressions or ()
    )


def _display_key(record: BibRecord) -> str:
    return record.key or record.label or record.logical_key or record.record_id


def _plain(text: str) -> str:
    """Drop BibTeX case-protection braces and collapse white space."""
    return " ".join(text.replace("{", "").replace("}", "").split())


def _short_title(title: str, limit: int = _SHORT_TITLE_CHARS) -> str:
    """The title cut at a word boundary to at most ``limit`` characters, with an ellipsis."""
    title = _plain(title)
    if len(title) <= limit:
        return title
    out = ""
    for word in title.split(" "):
        candidate = f"{out} {word}" if out else word
        if len(candidate) > limit - 1:
            break
        out = candidate
    if not out:
        out = title[: limit - 1]
    return out.rstrip(" ,.;:") + "…"


def _person_name(person: Any) -> str:
    if person.family:
        return _plain(" ".join(part for part in (person.von, person.family) if part))
    return _plain(person.literal or person.raw)


def _author_text(record: BibRecord) -> str:
    """``He``, ``Hochreiter and Schmidhuber`` or ``Devlin et al.``; empty without authors."""
    named = [p for p in record.authors if not p.is_others]
    names = [n for n in (_person_name(p) for p in named) if n]
    truncated = len(named) != len(record.authors)
    if not names:
        return ""
    if len(names) > 2 or truncated:
        return f"{names[0]} et al."
    return " and ".join(names)


def record_label(record: BibRecord) -> RecordRef:
    """The display label of ``record`` (without a link).

    Records with a citation key are shown by their key, in monospace. Records without one
    (references printed in a PDF, unkeyed bibliography items) are shown by first author, year
    and a short title, prefixed by their printed label (``[3]``) when they have one; their
    stable key (``pdf:<hash>``) is kept as monospace secondary text.
    """
    if record.key:
        return RecordRef(record.key, None)
    author = _author_text(record)
    year = str(record.issued.year) if record.issued is not None else "n.d."
    title_value = record.field_value("title")
    title = _short_title(title_value) if title_value else ""
    if author and title:
        text = f"{author} {year}, {title}"
    elif author:
        text = f"{author} {year}"
    elif title:
        text = f"{title} ({year})"
    else:
        return RecordRef(_display_key(record), None)
    if record.label:
        text = f"{record.label} {text}"
    if record.source_format is RecordSourceFormat.TEXT_REFERENCE:
        # a reference of a pasted or .txt/.docx/.odt list: its line says where it is, and its
        # internal key (named like a PDF reference's) would only confuse
        return RecordRef(text, None, mono=False)
    return RecordRef(text, None, secondary=record.logical_key or record.record_id, mono=False)


def _record_order(record: BibRecord) -> tuple[str, int, str]:
    return (record.location.path or "", record.ordinal, record.record_id)


def _issue_order(row: IssueRow) -> tuple[bool, int, tuple[str, int, int, str, str, str]]:
    return (row.suppressed, -row.issue.severity.rank, issue_sort_key(row.issue))


def _sorted_items(mapping: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple((k, mapping[k]) for k in sorted(mapping))


class _Refs:
    """Resolves record ids and ``group:<id>`` references to labelled links."""

    def __init__(self, records: Iterable[BibRecord], groups: Iterable[DuplicateGroup]) -> None:
        self._records: dict[str, RecordRef] = {}
        for r in records:
            plain = record_label(r)
            self._records[r.record_id] = RecordRef(
                plain.label, "#" + anchor_id("ref", r.record_id), plain.secondary, plain.mono
            )
        self._groups: dict[str, RecordRef] = {}
        for g in groups:
            canonical = next(m for m in g.members if m.record_id == g.canonical_record_id)
            label = f"group of {canonical.key or canonical.logical_key}"
            self._groups[g.group_id] = RecordRef(label, "#" + anchor_id("dup", g.group_id))

    def record(self, record_id: str) -> RecordRef:
        found = self._records.get(record_id)
        return found if found is not None else RecordRef(record_id, None)

    def any(self, ref: str) -> RecordRef:
        if ref.startswith("group:"):
            group_id = ref.removeprefix("group:")
            found = self._groups.get(group_id)
            return found if found is not None else RecordRef(ref, None)
        return self.record(ref)


def _source_rank(record: BibRecord) -> int:
    entry = SOURCE_TAG.get(record.source_format)
    return entry[0] if entry is not None else len(SOURCE_TAG)


def group_publications(
    records: Iterable[BibRecord], links: Iterable[RecordLink]
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Group records into publications using the alignment links (pure, deterministic).

    Records are visited by source precedence (.bib entries, then .bbl and LaTeX bibliography
    items, then PDF references), each in display order. A record linked to records of an
    earlier kind joins every publication those records belong to; any other record starts a
    publication of its own. Two .bib entries are therefore never merged here (duplicates are
    reported separately), and a printed reference aligned with two entries is listed under
    both. Returns ``(primary record id, member ids with the primary first)`` per publication,
    in publication order.
    """
    by_id = {r.record_id: r for r in records}
    neighbours: dict[str, set[str]] = {}
    for link in links:
        left, right = link.left_record_id, link.right_record_id
        if left in by_id and right in by_id:
            neighbours.setdefault(left, set()).add(right)
            neighbours.setdefault(right, set()).add(left)
    ordered = sorted(by_id.values(), key=lambda r: (_source_rank(r), _record_order(r)))
    position: dict[str, int] = {}
    owners_of: dict[str, tuple[str, ...]] = {}
    members: dict[str, list[str]] = {}
    for rec in ordered:
        rank = _source_rank(rec)
        owners = {
            owner
            for n in sorted(neighbours.get(rec.record_id, ()))
            if _source_rank(by_id[n]) < rank
            for owner in owners_of.get(n, ())
        }
        if owners:
            owners_of[rec.record_id] = tuple(sorted(owners, key=position.__getitem__))
            for owner in owners_of[rec.record_id]:
                members[owner].append(rec.record_id)
        else:
            position[rec.record_id] = len(position)
            owners_of[rec.record_id] = (rec.record_id,)
            members[rec.record_id] = [rec.record_id]
    return tuple((pid, tuple(members[pid])) for pid in sorted(position, key=position.__getitem__))


_VERDICT_RANK: Final[Mapping[Verdict, int]] = {v: i for i, v in enumerate(VERDICT_ORDER)}
_RETRACTION_RANK: Final[Mapping[RetractionStatus, int]] = {s: i for i, s in enumerate(RETRACTION_LABEL)}


def _worst_verdict(verdicts: Sequence[Verdict]) -> Verdict | None:
    return min(verdicts, key=lambda v: _VERDICT_RANK.get(v, len(_VERDICT_RANK))) if verdicts else None


def _worst_retraction(states: Sequence[RetractionStatus]) -> RetractionStatus | None:
    return min(states, key=lambda s: _RETRACTION_RANK.get(s, len(_RETRACTION_RANK))) if states else None


def _build_publications(
    groups: Sequence[tuple[str, tuple[str, ...]]], rows: Mapping[str, RecordRow], refs: _Refs
) -> tuple[PublicationRow, ...]:
    owners_of: dict[str, list[str]] = {}
    for primary_id, member_ids in groups:
        for mid in member_ids:
            owners_of.setdefault(mid, []).append(primary_id)
    out: list[PublicationRow] = []
    for primary_id, member_ids in groups:
        members: list[PublicationMember] = []
        for mid in member_ids:
            row = rows[mid]
            _, tag, singular, _ = SOURCE_TAG.get(row.record.source_format, (0, "", "record", "records"))
            members.append(
                PublicationMember(
                    row=row,
                    tag=tag,
                    source=singular,
                    shared_with=tuple(refs.record(o) for o in owners_of[mid] if o != primary_id),
                )
            )
        verified = [m.row.verification for m in members if m.row.verification is not None]
        verdicts = [v.verdict for v in verified]
        tags: list[str] = []
        for m in members:
            if m.tag not in tags:
                tags.append(m.tag)
        counts = [m.row.severity_counts for m in members]
        out.append(
            PublicationRow(
                primary=rows[primary_id],
                ref=refs.record(primary_id),
                members=tuple(members),
                sources=", ".join(tags),
                verdict=_worst_verdict(verdicts),
                verdicts_differ=len(set(verdicts)) > 1,
                retraction=_worst_retraction([v.retraction.status for v in verified]),
                severity_counts=(
                    sum(c[0] for c in counts),
                    sum(c[1] for c in counts),
                    sum(c[2] for c in counts),
                ),
            )
        )
    return tuple(out)


def _record_sources(records: Iterable[BibRecord]) -> tuple[tuple[str, int], ...]:
    """``(".bib entries", 11), (".bbl items", 10), ("PDF references", 10)``: records by kind."""
    counts: dict[tuple[int, str, str], int] = {}
    for rec in records:
        rank, _, singular, plural = SOURCE_TAG.get(
            rec.source_format, (len(SOURCE_TAG), "", "record", "records")
        )
        key = (rank, singular, plural)
        counts[key] = counts.get(key, 0) + 1
    return tuple((singular if n == 1 else plural, n) for (_, singular, plural), n in sorted(counts.items()))


def _publications_where(
    publications: Sequence[PublicationRow], test: Callable[[PublicationMember], bool]
) -> tuple[RecordRef, ...]:
    return tuple(p.ref for p in publications if any(test(m) for m in p.members))


def _has_verdict(verdict: Verdict) -> Callable[[PublicationMember], bool]:
    def test(m: PublicationMember) -> bool:
        v = m.row.verification
        return v is not None and v.verdict is verdict

    return test


def _has_retraction(states: frozenset[RetractionStatus]) -> Callable[[PublicationMember], bool]:
    def test(m: PublicationMember) -> bool:
        v = m.row.verification
        return v is not None and v.retraction.status in states

    return test


def _finding(
    code: str,
    label: str,
    tone: str,
    unit: str,
    explanation: str,
    items: Sequence[RecordRef],
    stage: str = "verdict",
    suppressed: int = 0,
) -> FindingRow:
    """A summary finding; ``stage`` is the pipeline stage whose results it counts."""
    return FindingRow(code, label, tone, len(items), unit, explanation, tuple(items), stage, suppressed)


def _build_findings(
    publications: Sequence[PublicationRow],
    issues: Sequence[IssueRow],
    groups: Sequence[GroupView],
) -> tuple[tuple[FindingRow, ...], tuple[FindingRow, ...]]:
    """The summary findings: those that matter most (:data:`KEY_FINDINGS`), then the rest."""
    active = [r for r in issues if not r.suppressed and r.issue.severity is not Severity.OFF]
    missing: list[str] = []
    for r in active:
        if r.issue.rule_id == RULE_CITED_MISSING:
            name = r.issue.key or r.issue.message
            if name not in missing:
                missing.append(name)
    uncited_records = {
        r.issue.record_id for r in active if r.issue.rule_id == RULE_UNCITED and r.issue.record_id
    }
    held = [r for r in issues if r.suppressed and r.issue.severity is not Severity.OFF]
    missing_held = len(
        {r.issue.key or r.issue.message for r in held if r.issue.rule_id == RULE_CITED_MISSING}
    )
    uncited_held = len(
        {r.issue.record_id for r in held if r.issue.rule_id == RULE_UNCITED and r.issue.record_id}
    )
    key = (
        _finding(
            "likely_fabricated",
            VERDICT_LABEL[Verdict.LIKELY_FABRICATED],
            "error",
            "publication",
            "No registry knows the work and independent signals point to fabrication. "
            "Find the original source before citing it.",
            _publications_where(publications, _has_verdict(Verdict.LIKELY_FABRICATED)),
        ),
        _finding(
            "id_points_elsewhere",
            VERDICT_LABEL[Verdict.ID_POINTS_ELSEWHERE],
            "error",
            "publication",
            "A DOI or other identifier resolves to a different work. Correct the identifier.",
            _publications_where(publications, _has_verdict(Verdict.ID_POINTS_ELSEWHERE)),
        ),
        _finding(
            "retracted",
            "Retracted or withdrawn",
            "error",
            "publication",
            "The work was retracted, partially retracted, withdrawn or removed.",
            _publications_where(publications, _has_retraction(RETRACTED_STATES)),
        ),
        _finding(
            "cited_missing",
            "Cited but missing from the bibliography",
            "error",
            "citation key",
            "The manuscript cites a key that no bibliography entry defines.",
            tuple(RecordRef(name, None) for name in sorted(missing)),
            "rules",
            missing_held,
        ),
        _finding(
            "uncited",
            "In the bibliography but never cited",
            "warning",
            "publication",
            "The entry is never cited in the manuscript.",
            _publications_where(publications, lambda m: m.row.record.record_id in uncited_records),
            "rules",
            uncited_held,
        ),
    )
    other = [
        _finding(
            v.value.lower(),
            VERDICT_LABEL[v],
            VERDICT_TONE[v],
            "publication",
            VERDICT_MEANING[v],
            _publications_where(publications, _has_verdict(v)),
        )
        for v in (
            Verdict.IDENTIFIER_CONFLICT,
            Verdict.HYBRID_SUSPECTED,
            Verdict.AMBIGUOUS,
            Verdict.METADATA_MISMATCH,
        )
    ]
    other.append(
        _finding(
            "expression_of_concern",
            RETRACTION_LABEL[RetractionStatus.EXPRESSION_OF_CONCERN],
            RETRACTION_TONE[RetractionStatus.EXPRESSION_OF_CONCERN],
            "publication",
            "The publisher has raised a concern about the work.",
            _publications_where(
                publications, _has_retraction(frozenset({RetractionStatus.EXPRESSION_OF_CONCERN}))
            ),
        )
    )
    other.append(
        _finding(
            "duplicates",
            "Duplicate entries",
            "warning",
            "group",
            "More than one entry describes the same publication.",
            tuple(RecordRef(g.title, "#" + g.anchor) for g in groups),
            "duplicates",
        )
    )
    return key, tuple(other)


def _field_pairs(fields: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    out: list[tuple[str, str]] = []
    for name in sorted(fields):
        fv = fields[name]
        raw = fv.raw if fv.raw is not None else fv.value
        out.append((name, "" if raw is None else raw))
    return tuple(out)


def _severity_counts(rows: Sequence[IssueRow]) -> tuple[int, int, int]:
    active = [r.issue.severity for r in rows if not r.suppressed]
    return (
        active.count(Severity.ERROR),
        active.count(Severity.WARNING),
        active.count(Severity.INFO),
    )


def _coverage_counts(v: VerificationResult | None) -> tuple[int, int, int]:
    if v is None:
        return (0, 0, 0)
    outcomes = [c.outcome for c in v.coverage]
    return (
        outcomes.count(Outcome.FOUND),
        outcomes.count(Outcome.NOT_FOUND),
        outcomes.count(Outcome.UNAVAILABLE),
    )


def _group_title(group: DuplicateGroup) -> str:
    keys = [m.key or m.logical_key for m in group.members]
    return ", ".join(keys)


def build_view(
    report: Report,
    metric_definitions: Sequence[MetricDefinition] = (),
    *,
    title: str | None = None,
) -> ReportView:
    """Assemble the template view of ``report`` (pure; all orders explicit and total)."""
    result = report.result
    manifest = report.manifest
    refs = _Refs(result.records, result.duplicate_groups)

    issue_rows_all = tuple(
        IssueRow(
            issue=i,
            ref=refs.record(i.record_id) if i.record_id else None,
            location=format_location(i.location),
            suppressed=_is_suppressed(i),
        )
        for i in result.issues
    )
    issues_by_record: dict[str, list[IssueRow]] = {}
    for row in issue_rows_all:
        if row.issue.record_id is not None:
            issues_by_record.setdefault(row.issue.record_id, []).append(row)

    verifications = {v.record_id: v for v in result.verifications}
    corrections_by_record: dict[str, list[Correction]] = {}
    for c in result.corrections:
        corrections_by_record.setdefault(c.record_id, []).append(c)
    review_by_record = {r.record_id: r.reasons for r in result.review_required}
    cite_counts: dict[str, int] = {}
    for occ in result.citations:
        for rid in sorted(set(occ.resolved_record_ids)):
            cite_counts[rid] = cite_counts.get(rid, 0) + 1

    records = []
    for rec in sorted(result.records, key=_record_order):
        rows = tuple(sorted(issues_by_record.get(rec.record_id, ()), key=_issue_order))
        verification = verifications.get(rec.record_id)
        found, not_found, unavailable = _coverage_counts(verification)
        records.append(
            RecordRow(
                record=rec,
                ref=refs.record(rec.record_id),
                anchor=anchor_id("ref", rec.record_id),
                source=display_path(rec.location.path),
                location=format_location(rec.location),
                verification=verification,
                issues=rows,
                severity_counts=_severity_counts(rows),
                found=found,
                not_found=not_found,
                unavailable=unavailable,
                corrections=tuple(corrections_by_record.get(rec.record_id, ())),
                review_reasons=tuple(review_by_record.get(rec.record_id, ())),
                citation_count=cite_counts.get(rec.record_id, 0),
                fields=_field_pairs(rec.fields),
                inherited=_field_pairs(rec.inherited),
            )
        )

    row_by_id = {row.record.record_id: row for row in records}
    publications = _build_publications(
        group_publications(result.records, result.record_links), row_by_id, refs
    )

    verdicts = [v.verdict for v in result.verifications]
    publication_verdicts = [p.verdict for p in publications]
    verdict_rows = tuple(
        CountRow(VERDICT_LABEL[v], VERDICT_TONE[v], v.value, verdicts.count(v), publication_verdicts.count(v))
        for v in VERDICT_ORDER
    )
    not_verified = sum(1 for r in result.records if r.record_id not in verifications)

    counted = [r for r in issue_rows_all if r.issue.severity is not Severity.OFF]
    category_rows: list[CategoryRow] = []
    for cat in RuleCategory:
        in_cat = [r for r in counted if r.issue.category is cat]
        if not in_cat:
            continue
        active = [r.issue.severity for r in in_cat if not r.suppressed]
        category_rows.append(
            CategoryRow(
                category=cat,
                counts=tuple(active.count(s) for s in COUNTED_SEVERITIES),
                suppressed=sum(1 for r in in_cat if r.suppressed),
                total=len(in_cat),
            )
        )
    active_all = [r.issue.severity for r in counted if not r.suppressed]
    severity_totals = tuple(active_all.count(s) for s in COUNTED_SEVERITIES)
    suppressed_total = sum(1 for r in counted if r.suppressed)

    states = [i.baseline_state for i in result.issues if i.baseline_state is not None]
    baseline_rows = (
        tuple(CountRow(BASELINE_LABEL[s], "neutral", s.value, states.count(s)) for s in BASELINE_ORDER)
        if states
        else ()
    )

    order = {r.record_id: _record_order(r) for r in result.records}
    corrections = tuple(
        CorrectionRow(c, refs.record(c.record_id), anchor_id("fix", c.correction_id))
        for c in sorted(
            result.corrections,
            key=lambda c: (_order_of(order, c.record_id), c.correction_id),
        )
    )
    review = tuple(
        ReviewRow(refs.record(r.record_id), tuple(r.reasons), r.record_id)
        for r in sorted(result.review_required, key=lambda r: _order_of(order, r.record_id))
    )

    groups = tuple(
        GroupView(
            group=g,
            anchor=anchor_id("dup", g.group_id),
            title=_group_title(g),
            members=tuple(
                MemberRow(m, refs.record(m.record_id), m.record_id == g.canonical_record_id)
                for m in g.members
            ),
            pairs=tuple(PairRow(refs.record(p.a), refs.record(p.b), p) for p in g.pairs),
            canonical=refs.record(g.canonical_record_id),
        )
        for g in result.duplicate_groups
    )
    related = tuple(RelatedRow(li, refs.any(li.a), refs.any(li.b)) for li in result.related_links)
    renames = tuple(RenameRow(k, refs.record(k.record_id)) for k in result.key_renames)
    mmap = result.key_migration_map
    migrations = (
        tuple(
            MigrationRow(m, refs.record(m.from_record_id), refs.any(f"group:{m.group_id}"))
            for m in mmap.migrations
        )
        if mmap
        else ()
    )

    citations = tuple(
        CitationRow(
            occ, format_location(occ.location), tuple(refs.record(r) for r in occ.resolved_record_ids)
        )
        for occ in result.citations
    )
    links = tuple(
        LinkRow(li, refs.record(li.left_record_id), refs.record(li.right_record_id))
        for li in result.record_links
    )
    renders = tuple(RenderRow(r, len(r.entries), len(r.findings)) for r in result.renders)
    comparisons = tuple(
        ComparisonRow(c, refs.record(c.expected_record_id), refs.record(c.actual_record_id))
        for c in result.style_comparisons
    )

    definitions = {d.key: d for d in metric_definitions}
    metrics = tuple(
        MetricRow(
            metric=m,
            name=definitions[m.key].name if m.key in definitions else "",
            measurement=definitions[m.key].measurement_function if m.key in definitions else "",
            breakdown=tuple((k, m.breakdown[k]) for k in sorted(m.breakdown)),
        )
        for m in result.metrics
    )

    descriptors = {d.id: d for d in report.rules}
    applicability = {a.rule_id: a for a in result.rule_applicability}
    issue_counts: dict[str, int] = {}
    for i in result.issues:
        issue_counts[i.rule_id] = issue_counts.get(i.rule_id, 0) + 1
    rule_ids = sorted(set(descriptors) | set(applicability) | set(issue_counts))
    rules = tuple(
        RuleRow(rid, descriptors.get(rid), applicability.get(rid), issue_counts.get(rid, 0))
        for rid in rule_ids
    )

    suggestions = tuple(
        SuggestionRow(s, refs.record(s.record_id) if s.record_id else None, format_location(s.location))
        for s in result.suggestions
    )
    diagnostics = tuple(
        DiagnosticRow(d, diagnostic_message(d), format_location(d.location)) for d in result.diagnostics
    )
    input_problems = _input_problems(diagnostics)

    issues = tuple(sorted(issue_rows_all, key=_issue_order))
    key_findings, other_findings = _build_findings(publications, issues, groups)
    board = board_rows(publications, lambda code: _report_board_href(code, bool(corrections)))
    page_title = title or f"CiteProof report: {manifest.command}"
    reference_list_views = reference_lists(report)
    unreadable = sum(
        1
        for rl in reference_list_views
        for item in rl.items
        if item.read_tier is ReadTier.UNREADABLE
        and (item.verification is None or item.verification.verdict is Verdict.NOT_CHECKED)
    )
    no_doi = sum(
        1
        for rl in reference_list_views
        for item in rl.items
        if item.no_doi and (item.verification is None or item.verification.verdict is Verdict.NOT_CHECKED)
    )
    list_nav = (
        (NavItem("reference-list", "Reference list", sum(len(rl.items) for rl in reference_list_views)),)
        if reference_list_views
        else ()
    )
    nav = (
        NavItem("summary", "Summary", None),
        NavItem("verdicts", "Verdicts and issues", None),
        *list_nav,
        NavItem("references", "References", len(publications)),
        NavItem("issues", "Issues", len(issues)),
        NavItem("corrections", "Corrections", len(corrections)),
        NavItem("review", "Review required", len(review)),
        NavItem("duplicates", "Duplicates", len(groups)),
        NavItem("citations", "Citations", len(citations)),
        NavItem("style", "Style", len(renders)),
        NavItem("statistics", "Statistics", len(metrics)),
        NavItem("suggestions", "Manuscript suggestions", len(suggestions)),
        NavItem("rules", "Rules", len(rules)),
        NavItem("diagnostics", "Diagnostics", len(diagnostics)),
        NavItem("details", "Record details", len(records)),
        NavItem("manifest", "Run manifest", None),
    )
    versions = manifest.versions
    return ReportView(
        report=report,
        title=page_title,
        stages=manifest.stages_run,
        nav=nav,
        records=tuple(records),
        publications=publications,
        record_sources=_record_sources(result.records),
        key_findings=key_findings,
        other_findings=other_findings,
        verdict_rows=verdict_rows,
        not_verified=not_verified,
        verdict_meanings=tuple(
            (VERDICT_LABEL[v], VERDICT_TONE[v], _meaning(v, unreadable, no_doi), v.value)
            for v in VERDICT_ORDER
        ),
        severities=COUNTED_SEVERITIES,
        severity_totals=severity_totals,
        category_rows=tuple(category_rows),
        suppressed_total=suppressed_total,
        baseline_rows=baseline_rows,
        issues=issues,
        corrections=corrections,
        review=review,
        groups=groups,
        related=related,
        renames=renames,
        migrations=migrations,
        citations=citations,
        links=links,
        renders=renders,
        comparisons=comparisons,
        metrics=metrics,
        rules=rules,
        suggestions=suggestions,
        diagnostics=diagnostics,
        packages=_sorted_items(versions.packages),
        plugins=_sorted_items(versions.plugins),
        data_hashes=_sorted_items(versions.data),
        datasets=_sorted_items(versions.datasets),
        input_problems=input_problems,
        board=board,
        headline=headline(board, len(publications), key_findings, severity_totals[0], unreadable, no_doi),
        primary=primary_action(
            board,
            severity_totals[0],
            "#issues",
            key_findings,
            lambda code: "#" + anchor_id("finding", code),
        ),
        reference_lists=reference_list_views,
        unreadable=unreadable,
        no_doi=no_doi,
    )


def _order_of(order: Mapping[str, tuple[str, int, str]], record_id: str) -> tuple[str, int, str]:
    """Display order of a record id; ids of records not in the result sort last."""
    return order.get(record_id, ("\U0010ffff", 0, record_id))


# ----------------------------------------------------------------------------- rendering
def stylesheet_csp(stylesheet: str) -> str:
    """Content-Security-Policy that allows only the embedded stylesheet (by hash) and nothing else."""
    digest = base64.b64encode(hashlib.sha256(stylesheet.encode("utf-8")).digest()).decode("ascii")
    return (
        "default-src 'none'; "
        f"style-src 'sha256-{digest}'; "
        "img-src 'none'; font-src 'none'; connect-src 'none'; script-src 'none'; "
        "base-uri 'none'; form-action 'none'"
    )


def _check_stylesheet(stylesheet: str) -> None:
    if "</" in stylesheet or "<!--" in stylesheet:
        raise ValueError("the stylesheet must not contain '</' or '<!--' (it is embedded in <style>)")
    if "@import" in stylesheet or "url(" in stylesheet:
        raise ValueError("the embedded stylesheet must not reference external resources")


def _clean_text(text: str) -> str:
    """Replace characters HTML does not allow (C0 controls, lone surrogates) with U+FFFD, and
    show direction controls and C1 controls as codes (:func:`~citeproof.report.textsafe.escape_controls`)."""
    text = escape_controls(text.translate(_CONTROL_TABLE))
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        text = "".join("\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in text)
    return text


def _report_environment(env: Environment) -> Environment:
    """An overlay of ``env`` with the settings the report relies on, plus :data:`FILTERS`.

    The overlay gets its own template cache (templates compiled under the caller's settings
    are never reused) and its own filter mapping, so ``env`` itself is left unchanged.
    """
    overlay = env.overlay(
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        cache_size=_TEMPLATE_CACHE_SIZE,
    )
    overlay.filters = {**env.filters, **FILTERS}
    return overlay


def report_stylesheet(stylesheet: str, env: Environment) -> str:
    """The text of the report's ``<style>`` element: ``stylesheet`` (the shared
    ``citeproof.css``) followed by the report's print rules (:data:`REPORT_PRINT_TEMPLATE`).

    Raises ValueError when the text could leave the ``<style>`` element or load anything."""
    print_rules = env.get_template(REPORT_PRINT_TEMPLATE).render()
    text = stylesheet.rstrip("\n") + "\n\n" + print_rules.lstrip("\n")
    if not text.endswith("\n"):
        text += "\n"
    _check_stylesheet(text)
    return text


def render_html(
    report: Report,
    env: Environment,
    *,
    stylesheet: str,
    metric_definitions: Sequence[MetricDefinition] = (),
    evidence_base: str | None = None,
    title: str | None = None,
) -> bytes:
    """Render ``report`` as one self-contained UTF-8 HTML document.

    ``env`` must load the package templates (``citeproof.adapters.templates``); ``stylesheet``
    is the text of ``citeproof.css`` (the report's print rules are appended to it, see
    :func:`report_stylesheet`). ``metric_definitions`` adds metric names to the statistics
    table. ``evidence_base`` turns evidence ids into links (``<base><evidence_id>``); the
    static report leaves it unset because evidence bodies are not part of the file.
    """
    report_env = _report_environment(env)
    stylesheet = report_stylesheet(stylesheet, report_env)
    view = build_view(report, metric_definitions, title=title)
    template = report_env.get_template(REPORT_TEMPLATE)
    html = template.render(
        view=view,
        report=report,
        manifest=report.manifest,
        result=report.result,
        page_title=view.title,
        header_context=f"{report.manifest.command} report, as of {report.manifest.as_of_date}",
        inline_css=Markup(stylesheet),  # noqa: S704 - checked by _check_stylesheet
        csp=stylesheet_csp(stylesheet),
        evidence_base=evidence_base,
        generator_id=GENERATOR_ID,
        tagline_html=Markup(tagline_html()),  # noqa: S704 - built from constants
    )
    html = _clean_text(html)
    if not html.endswith("\n"):
        html += "\n"
    return html.encode("utf-8")
