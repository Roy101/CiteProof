"""Manuscript correction suggestions: where in the manuscript a finding is (PDF page and page
label, or file and line), which reference and rule it concerns, the text as written and the
proposed text, with the evidence behind it. Exported as JSON, CSV and a plain-text
(Markdown) list sorted by location.

:func:`build_suggestions` derives one :class:`~citeproof.model.suggestion.ManuscriptSuggestion`
per manuscript finding of a result, merged with any suggestion already in
``AnalysisResult.suggestions``. A manuscript finding is an issue that is not suppressed, not
an engine or extraction diagnostic and not a baseline ``absent`` record, and that either

* belongs to citation coverage or citation consistency (category ``coverage`` or
  ``consistency``: manuscript-wide by nature), or
* is located in a manuscript input (``.tex`` or PDF) and is a style finding, a warning or
  error, or carries a proposed value.

**Location.** The issue's own location; for a finding about a bibliography record (or one
without a location) the printed reference in the PDF when the record is aligned to one
(:class:`~citeproof.model.links.RecordLink` chains, e.g. ``.bib`` -> ``.bbl`` -> PDF), so the
page is the page the reader sees. Pages are never guessed: without one the suggestion says why
(``no_pdf_or_synctex`` when the run has no PDF input; ``location_not_mapped`` when it has one
but this location could not be placed on a page). ``.synctex`` files are not read, so a
``.tex`` line has no page.

**Text.** ``original_text`` is the issue's original value, else the citation as written
(``\\cite{a,b}`` from the parsed command, the printed labels of a PDF citation), else the
printed reference text of an extracted record, else the key. ``proposed_text`` is the issue's
expected value, else the field changes of its correction, else ``None`` (manual action).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Final

from citeproof.model.base import canonical_dumps, export_jsonable
from citeproof.model.citation import CitationOccurrence
from citeproof.model.correction import Correction
from citeproof.model.document import InputArtifact
from citeproof.model.enums import (
    BaselineState,
    CitationVia,
    DiffOp,
    InputFormat,
    InputRole,
    RecordSourceFormat,
    RuleCategory,
    Severity,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.model.issue import Issue
from citeproof.model.links import RecordLink
from citeproof.model.location import SourceLocation
from citeproof.model.manifest import RESULT_SORT_KEYS, AnalysisResult, Report
from citeproof.model.record import BibRecord, record_sort_key
from citeproof.model.suggestion import ManuscriptSuggestion
from citeproof.report.bib_exports import csv_bytes

__all__ = [
    "SUGGESTIONS_FORMAT",
    "SUGGESTION_CSV_COLUMNS",
    "build_suggestions",
    "is_manuscript_finding",
    "suggestion_for",
    "suggestion_sort_key",
    "suggestions_csv",
    "suggestions_json",
    "suggestions_markdown",
]

#: ``format`` member of the JSON export.
SUGGESTIONS_FORMAT: Final = "citeproof-manuscript-suggestions/1"
#: Column order of the CSV export.
SUGGESTION_CSV_COLUMNS: Final[tuple[str, ...]] = (
    "path",
    "line",
    "column",
    "pdf_page",
    "page_label",
    "page_unavailable_reason",
    "key",
    "record_id",
    "rule_ids",
    "original_text",
    "proposed_text",
    "evidence_ids",
)

_MANUSCRIPT_WIDE: Final = frozenset({RuleCategory.COVERAGE, RuleCategory.CONSISTENCY})
_NOT_SUGGESTED: Final = frozenset({RuleCategory.ENGINE, RuleCategory.EXTRACTION})
_ACTIONABLE: Final = frozenset({Severity.WARNING, Severity.ERROR})
_MD_SPECIAL: Final = re.compile(r"([\\`*_\[\]<>#|])")
_WS: Final = re.compile(r"\s+")
_REASON_TEXT: Final[dict[str, str]] = {
    "no_pdf_or_synctex": "no page: the run has no PDF and no SyncTeX data",
    "location_not_mapped": "no page: this location could not be placed on a PDF page",
}


# --------------------------------------------------------------------------- selection
def _manuscript_artifacts(inputs: Sequence[InputArtifact]) -> frozenset[str]:
    return frozenset(a.artifact_id for a in inputs if a.role is InputRole.MANUSCRIPT)


def _in(location: SourceLocation | None, artifacts: frozenset[str]) -> bool:
    return location is not None and location.artifact_id is not None and location.artifact_id in artifacts


def is_manuscript_finding(
    issue: Issue, manuscript: frozenset[str], records: Mapping[str, BibRecord] | None = None
) -> bool:
    """True if ``issue`` becomes a manuscript suggestion (see the module docstring);
    ``manuscript`` holds the artifact ids of the ``.tex`` and PDF inputs."""
    if issue.suppressions or issue.baseline_state is BaselineState.ABSENT or issue.severity is Severity.OFF:
        return False
    if issue.category in _NOT_SUGGESTED:
        return False
    if issue.category in _MANUSCRIPT_WIDE:
        return True
    record = (records or {}).get(issue.record_id or "")
    located = _in(issue.location, manuscript) or (
        issue.location is None and record is not None and _in(record.location, manuscript)
    )
    if not located:
        return False
    return (
        issue.category is RuleCategory.STYLE
        or issue.severity in _ACTIONABLE
        or issue.expected is not None
        or issue.fix is not None
    )


# --------------------------------------------------------------------------- building
def _pdf_reference_of(
    record_id: str, records: Mapping[str, BibRecord], neighbours: Mapping[str, Sequence[str]]
) -> BibRecord | None:
    """The PDF reference aligned with ``record_id`` (directly or through other aligned
    records); the first by record order when there are several."""
    seen = {record_id}
    frontier = [record_id]
    found: list[BibRecord] = []
    while frontier:
        nxt: list[str] = []
        for rid in frontier:
            for other in neighbours.get(rid, ()):
                if other in seen:
                    continue
                seen.add(other)
                nxt.append(other)
                rec = records.get(other)
                if rec is not None and rec.source_format is RecordSourceFormat.PDF_REFERENCE:
                    found.append(rec)
        frontier = sorted(nxt, key=record_sort_key)
    if not found:
        return None
    return min(found, key=lambda r: record_sort_key(r.record_id))


def _neighbours(links: Iterable[RecordLink]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for link in links:
        out.setdefault(link.left_record_id, []).append(link.right_record_id)
        out.setdefault(link.right_record_id, []).append(link.left_record_id)
    return {k: sorted(v, key=record_sort_key) for k, v in sorted(out.items())}


def _same_place(a: SourceLocation, b: SourceLocation) -> bool:
    if a.artifact_id is None or a.artifact_id != b.artifact_id:
        return False
    if a.byte_start is not None:
        return a.byte_start == b.byte_start and a.byte_end == b.byte_end
    return a.pdf_page is not None and a.pdf_page == b.pdf_page and a.regions == b.regions


def _citation_at(
    location: SourceLocation | None, citations: Sequence[CitationOccurrence]
) -> CitationOccurrence | None:
    if location is None:
        return None
    for c in citations:
        if _same_place(c.location, location):
            return c
    return None


def _citation_text(c: CitationOccurrence) -> str:
    if c.via is CitationVia.LATEX_COMMAND and c.command:
        return "\\" + c.command + "{" + ",".join(c.keys) + "}"
    if c.labels:
        return ", ".join(c.labels)
    return ",".join(c.keys)


def _fix_text(fix: Correction) -> str:
    parts: list[str] = []
    for d in fix.diffs:
        if d.op is DiffOp.REMOVE:
            parts.append(f"remove {d.field}")
        else:
            parts.append(f"{d.field} = {d.after}")
    return "; ".join(parts)


def _evidence(issue: Issue) -> tuple[EvidenceRef, ...]:
    refs: dict[str, EvidenceRef] = {}
    pool = list(issue.evidence)
    if issue.fix is not None:
        for d in issue.fix.diffs:
            pool.extend(d.evidence)
    for ref in pool:
        key = ref.stable_json().decode("utf-8")
        refs.setdefault(key, ref)
    return tuple(refs[k] for k in sorted(refs))


def suggestion_for(
    issue: Issue,
    *,
    records: Mapping[str, BibRecord],
    citations: Sequence[CitationOccurrence],
    neighbours: Mapping[str, Sequence[str]],
    has_pdf: bool,
) -> ManuscriptSuggestion:
    """The suggestion for one manuscript finding."""
    record = records.get(issue.record_id) if issue.record_id is not None else None
    location = issue.location
    if location is None and issue.related_locations:
        location = issue.related_locations[0]
    about_record = record is not None and (location is None or location.artifact_id == record.artifact_id)
    if record is not None and about_record:
        if location is None:
            location = record.location
        if location.pdf_page is None:
            printed = _pdf_reference_of(record.record_id, records, neighbours)
            if printed is not None:
                location = printed.location
    if location is None:
        location = SourceLocation()
    citation = _citation_at(issue.location, citations)
    if issue.original is not None:
        original = issue.original
    elif citation is not None:
        original = _citation_text(citation)
    elif record is not None and about_record and record.source_format is not RecordSourceFormat.BIBTEX_ENTRY:
        original = _WS.sub(" ", record.raw_text).strip() if record.key is None else record.key
    else:
        original = issue.key or (record.key if record is not None and record.key else "")
    if issue.expected is not None:
        proposed: str | None = issue.expected
    elif issue.fix is not None:
        proposed = _fix_text(issue.fix)
    else:
        proposed = None
    reason = None
    if location.pdf_page is None:
        reason = "location_not_mapped" if has_pdf else "no_pdf_or_synctex"
    return ManuscriptSuggestion(
        location=location,
        page_unavailable_reason=reason,
        record_id=issue.record_id,
        key=issue.key if issue.key is not None else (record.key if record is not None else None),
        rule_ids=(issue.rule_id,),
        original_text=original,
        proposed_text=proposed,
        evidence=_evidence(issue),
    )


def suggestion_sort_key(s: ManuscriptSuggestion) -> tuple[object, ...]:
    """Total order: the ``AnalysisResult`` key, then the proposal and the full content."""
    return (
        *RESULT_SORT_KEYS["suggestions"](s),
        s.proposed_text is None,
        s.proposed_text or "",
        s.stable_json(),
    )


def _merge(items: Iterable[ManuscriptSuggestion]) -> tuple[ManuscriptSuggestion, ...]:
    """One suggestion per (location, reference, original and proposed text); rule ids and
    evidence are united."""
    groups: dict[bytes, list[ManuscriptSuggestion]] = {}
    for s in items:
        ident = canonical_dumps(
            [
                export_jsonable(s.location),
                s.page_unavailable_reason,
                s.record_id,
                s.key,
                s.original_text,
                s.proposed_text,
            ]
        )
        groups.setdefault(ident, []).append(s)
    merged: list[ManuscriptSuggestion] = []
    for ident in sorted(groups):
        members = groups[ident]
        first = members[0]
        rule_ids = sorted({r for m in members for r in m.rule_ids})
        evidence: dict[bytes, EvidenceRef] = {}
        for m in members:
            for ref in m.evidence:
                evidence.setdefault(ref.stable_json(), ref)
        merged.append(
            first.model_copy(
                update={
                    "rule_ids": tuple(rule_ids),
                    "evidence": tuple(evidence[k] for k in sorted(evidence)),
                }
            )
        )
    return tuple(sorted(merged, key=suggestion_sort_key))


def build_suggestions(
    result: AnalysisResult, inputs: Sequence[InputArtifact]
) -> tuple[ManuscriptSuggestion, ...]:
    """Every manuscript suggestion of ``result`` (derived from its issues and merged with
    ``result.suggestions``), sorted by :func:`suggestion_sort_key`."""
    manuscript = _manuscript_artifacts(inputs)
    has_pdf = any(a.format is InputFormat.PDF for a in inputs)
    records = {r.record_id: r for r in result.records}
    neighbours = _neighbours(result.record_links)
    derived = [
        suggestion_for(i, records=records, citations=result.citations, neighbours=neighbours, has_pdf=has_pdf)
        for i in result.issues
        if is_manuscript_finding(i, manuscript, records)
    ]
    return _merge([*result.suggestions, *derived])


# --------------------------------------------------------------------------- exports
def suggestions_json(report: Report) -> bytes:
    """``{"format", "result_hash", "suggestions": [...]}`` as canonical JSON."""
    items = build_suggestions(report.result, report.manifest.inputs)
    return canonical_dumps(
        {
            "format": SUGGESTIONS_FORMAT,
            "result_hash": report.manifest.result_hash,
            "suggestions": [export_jsonable(s) for s in items],
        }
    )


def _cell(value: object) -> str:
    return "" if value is None else str(value)


def suggestions_csv(report: Report) -> bytes:
    """One row per suggestion (:data:`SUGGESTION_CSV_COLUMNS`), RFC 4180, UTF-8."""
    rows = (
        (
            _cell(s.location.path),
            _cell(s.location.line),
            _cell(s.location.column),
            _cell(s.location.pdf_page),
            _cell(s.location.page_label),
            _cell(s.page_unavailable_reason),
            _cell(s.key),
            _cell(s.record_id),
            ";".join(s.rule_ids),
            s.original_text,
            _cell(s.proposed_text),
            ";".join(e.evidence_id for e in s.evidence),
        )
        for s in build_suggestions(report.result, report.manifest.inputs)
    )
    return csv_bytes(SUGGESTION_CSV_COLUMNS, rows)


def _md(text: str) -> str:
    return _MD_SPECIAL.sub(r"\\\1", _WS.sub(" ", text).strip())


def _where(s: ManuscriptSuggestion) -> str:
    loc = s.location
    if loc.pdf_page is not None:
        where = f"Page {loc.pdf_page}"
        if loc.page_label is not None and loc.page_label != str(loc.pdf_page):
            where += f" (printed page {loc.page_label})"
        if loc.line is not None:
            where += f", line {loc.line}"
        return where
    if loc.line is not None:
        where = f"Line {loc.line}" + (f", column {loc.column}" if loc.column is not None else "")
    else:
        where = "No line"
    return f"{where}; {_REASON_TEXT[s.page_unavailable_reason or 'no_pdf_or_synctex']}"


def suggestions_markdown(report: Report) -> bytes:
    """A plain-text (Markdown) list grouped by file and sorted by location."""
    items = build_suggestions(report.result, report.manifest.inputs)
    lines = [
        "# Manuscript correction suggestions",
        "",
        f"Run result: {report.manifest.result_hash}",
        f"Suggestions: {len(items)}",
    ]
    current: str | None = None
    for s in items:
        group = s.location.path or ""
        if group != current:
            current = group
            heading = _md(group) if group else "Bibliography-wide findings"
            lines.extend(["", f"## {heading}", ""])
        ref = f"`{s.key}`" if s.key and "`" not in s.key else _md(s.key or "")
        head = f"- {_where(s)}: {', '.join(s.rule_ids)}"
        if ref:
            head += f", reference {ref}"
        lines.append(head)
        lines.append(f"  - Original: {_md(s.original_text) if s.original_text else '(none)'}")
        proposed = _md(s.proposed_text) if s.proposed_text is not None else "manual action required"
        lines.append(f"  - Proposed: {proposed}")
        if s.evidence:
            refs = ", ".join(f"{e.provider} {e.evidence_id[:12]}" for e in s.evidence)
            lines.append(f"  - Evidence: {refs}")
    if not items:
        lines.extend(["", "No manuscript findings."])
    return ("\n".join(lines) + "\n").encode("utf-8")
