"""BibTeX exports of a run and the citation-key migration map.

* ``bib-corrected`` (:func:`corrected_bibs`): every input ``.bib`` file with the accepted
  corrections written into its ORIGINAL bytes by the span writer. Accepted means approved
  and, unless the caller says otherwise, ``autofix`` corrections that were not rejected
  (:func:`citeproof.core.corrections.planner.select_applicable`). The span writer lives in
  ``formats``, which this pure layer does not import, so the caller passes it in as a
  :class:`CorrectionWriter` (``pipeline.stages.corrections.apply_corrections``). Bytes outside
  the edited spans are copied unchanged: entries without an accepted correction (unresolved
  ones included) are byte-identical to the input.
* ``bib-extracted`` (:func:`bib_extracted`): the records extracted from a PDF reference list,
  a ``.bbl`` or a hand-written ``thebibliography`` as new BibTeX entries. Every entry is
  preceded by an ``@comment`` block with its source, printed label, how its key was chosen,
  its confidence and every field below ``high`` confidence (reason codes and alternative
  readings), and carries an ``x-citeproof-confidence`` field with the lowest confidence of the
  entry and its fields. Values are the extracted text, never completed or corrected.
* ``bib-review`` (:func:`bib_review`): every entry listed in ``AnalysisResult.review_required``
  with its reasons, its findings and its pending corrections as an ``@comment`` block, followed
  by the entry as written in its ``.bib`` file (or, for an extracted record, the extracted
  entry). An entry to which the corrected copy adds a field (a fill) is listed too (reason
  ``fill:added``), with each added field, its value, the registry and the evidence id.
* :func:`with_decisions`: the report with the decisions stored in the project now instead of
  the ones the run recorded (``?decisions=current`` of the export route), so that a download
  reflects decisions taken after the run without a new run.
* ``migration-map`` (:func:`migration_map_json`, :func:`migration_map_csv`): the flattened
  :class:`~citeproof.model.duplicates.KeyMigrationMap`; the JSON is the model itself and
  validates back into it.

Every function is pure and deterministic: the output depends only on the report (and, for
``bib-corrected``, the input bytes and the writer).
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from citeproof.core.consistency.alignment import ExtractedBibEntry, FieldAnnotation, extracted_bib_entries
from citeproof.core.corrections.planner import CORRECTION_REASONS, correction_review_reasons
from citeproof.core.corrections.protect import protect_names
from citeproof.core.hashing import canonical_sha256
from citeproof.core.normalize.latex import VERBATIM_FIELDS, encode_non_ascii
from citeproof.model.base import sha256_hex
from citeproof.model.correction import Correction
from citeproof.model.document import Document, InputArtifact
from citeproof.model.duplicates import KeyMigrationMap
from citeproof.model.enums import (
    ApprovalState,
    Confidence,
    CorrectionKind,
    CorrectionMode,
    DiffOp,
    InputFormat,
)
from citeproof.model.issue import Issue
from citeproof.model.location import SourceLocation
from citeproof.model.manifest import Report
from citeproof.model.record import BibRecord, record_sort_key
from citeproof.model.suggestion import ReviewRequired
from citeproof.report.csv_report import formula_guard
from citeproof.report.textsafe import escape_controls

__all__ = [
    "BIBLIOGRAPHY_FORMATS",
    "CONFIDENCE_FIELD",
    "EXPORT_KINDS",
    "MIGRATION_CSV_COLUMNS",
    "AppliedLike",
    "CorrectedBib",
    "CorrectionWriter",
    "bib_extracted",
    "bib_review",
    "bibliography_inputs",
    "comment_block",
    "corrected_bibs",
    "corrected_name",
    "csv_bytes",
    "describe_location",
    "export_files",
    "extracted_entries",
    "migration_map",
    "migration_map_csv",
    "migration_map_json",
    "reference_list_bib",
    "review_rows",
    "with_decisions",
]

#: Export kinds produced by this module (names as in the REST API and ``report.formats``).
EXPORT_KINDS: Final[tuple[str, ...]] = ("bib-corrected", "bib-extracted", "bib-review", "migration-map")
#: Input formats whose files ``bib-corrected`` rewrites.
BIBLIOGRAPHY_FORMATS: Final[frozenset[InputFormat]] = frozenset({InputFormat.BIBTEX, InputFormat.BIBLATEX})
#: Field that carries the confidence of an extracted entry.
CONFIDENCE_FIELD: Final = "x-citeproof-confidence"
#: Column order of the migration map CSV.
MIGRATION_CSV_COLUMNS: Final[tuple[str, ...]] = (
    "from",
    "to",
    "class",
    "group_id",
    "from_record_id",
    "key_comparison",
    "evidence_ids",
)

_FILE_NAMES: Final[dict[str, str]] = {
    "bib-extracted": "extracted.bib",
    "bib-review": "review-required.bib",
    "migration-map": "migration-map.json",
    "migration-map-csv": "migration-map.csv",
}
_WS: Final = re.compile(r"\s+")
_KEY_FORBIDDEN: Final = re.compile(r"[\s,{}()\"#%=\\~]")
#: Plain text -> LaTeX for characters that are special in BibTeX or LaTeX. Braces become
#: text macros because BibTeX counts every brace, escaped or not.
_TEXT_ESCAPES: Final[dict[str, str]] = {
    "\\": r"\textbackslash{}",
    "{": r"\textbraceleft{}",
    "}": r"\textbraceright{}",
    "&": r"\&",
    "%": r"\%",
    "#": r"\#",
    "$": r"\$",
    "_": r"\_",
    "^": r"\textasciicircum{}",
    "~": r"\textasciitilde{}",
}
_NAME_FIELDS: Final = frozenset({"author", "editor", "translator", "bookauthor", "editora", "editorb"})
_SOURCE_NAMES: Final[dict[str, str]] = {
    "pdf_reference": "PDF reference list",
    "text_reference": "plain-text reference list",
    "bbl_bibitem": ".bbl \\bibitem",
    "biblatex_bbl_entry": "biblatex .bbl entry",
    "latex_thebibliography": "thebibliography environment",
    "bibtex_entry": "BibTeX entry",
    "biblatex_entry": "biblatex entry",
}
_KEY_SOURCES: Final[dict[str, str]] = {
    "citation_key": "the record's own citation key",
    "linked_entry": "the key of the aligned .bib entry",
    "generated": "generated from the first author's family name, the year and the first title word",
}


# --------------------------------------------------------------------------- shared helpers
class _Lines:
    """A write-only text sink for :mod:`csv` (pure: no ``io``)."""

    def __init__(self) -> None:
        self.parts: list[str] = []

    def write(self, text: str) -> int:
        self.parts.append(text)
        return len(text)


def csv_bytes(header: Sequence[str], rows: Iterable[Sequence[str]]) -> bytes:
    """RFC 4180 CSV (``\\r\\n`` line ends, minimal quoting), UTF-8, header row first. Every
    cell passes the spreadsheet formula guard of the other CSV exports
    (:func:`citeproof.report.csv_report.formula_guard`): keys, paths and texts are user data."""
    sink = _Lines()
    writer = csv.writer(sink, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(header)
    for row in rows:
        writer.writerow([formula_guard(cell) for cell in row])
    return "".join(sink.parts).encode("utf-8")


def _comment_text(text: str) -> str:
    """One line of comment text that cannot end the block or start a new one: whitespace
    collapsed, braces as parentheses, ``@`` spelled out, direction controls shown as codes."""
    flat = _WS.sub(" ", escape_controls(text)).strip()
    return flat.replace("{", "(").replace("}", ")").replace("@", "(at)")


def comment_block(title: str, lines: Sequence[str] = ()) -> str:
    """An ``@comment{...}`` block: ``title`` on the first line, then one indented line per
    item. Every line is sanitised (:func:`_comment_text`), so the block always re-parses as a
    single comment."""
    body = [_comment_text(title)] + ["  " + _comment_text(line) for line in lines if line.strip()]
    return "@comment{" + "\n".join(body) + "}\n"


def describe_location(location: SourceLocation | None) -> str:
    """``refs.bib, line 5`` / ``paper.pdf, page 2 (label iii)`` / ``(no location)``."""
    if location is None:
        return "(no location)"
    parts = [location.path or (location.artifact_id[:16] if location.artifact_id else "(unknown file)")]
    if location.pdf_page is not None:
        page = f"page {location.pdf_page}"
        if location.page_label is not None and location.page_label != str(location.pdf_page):
            page += f" (label {location.page_label})"
        parts.append(page)
    if location.line is not None:
        parts.append(f"line {location.line}")
    return ", ".join(parts)


def _plain_to_latex(name: str, text: str) -> str:
    """Extracted plain text as the inside of a braced BibTeX value."""
    flat = _WS.sub(" ", text).strip()
    if name in VERBATIM_FIELDS and "{" not in flat and "}" not in flat:
        return flat
    escaped = (
        "".join(_TEXT_ESCAPES.get(ch, ch) for ch in flat).replace("\u2014", "---").replace("\u2013", "--")
    )
    encoded = encode_non_ascii(escaped)
    if name in _NAME_FIELDS:
        encoded = protect_names(encoded)
    return encoded


def _raw_value(name: str, text: str) -> str:
    return "{" + _plain_to_latex(name, text) + "}"


def _min_confidence(entry: ExtractedBibEntry) -> Confidence:
    ranked = [entry.confidence, *(a.confidence for a in entry.annotations)]
    return min(ranked, key=lambda c: c.rank)


def _format_entry(entry_type: str, key: str, fields: Sequence[tuple[str, str]]) -> str:
    lines = [f"@{entry_type}{{{key},"]
    lines.extend(f"  {name} = {raw}," for name, raw in fields)
    lines.append("}")
    return "\n".join(lines) + "\n"


def _safe_key(key: str) -> str:
    """A key BibTeX can read: characters that end or break a key are replaced by ``-``."""
    cleaned = _KEY_FORBIDDEN.sub("-", key).strip("-")
    return cleaned or "ref"


def _annotation_line(a: FieldAnnotation) -> str:
    line = f"field {a.field}: {a.confidence.value}"
    if a.reasons:
        line += " (" + ", ".join(a.reasons) + ")"
    if a.alternatives:
        line += "; alternative readings: " + " | ".join(a.alternatives)
    return line


# --------------------------------------------------------------------------- bib-corrected
class AppliedLike(Protocol):
    """What a :class:`CorrectionWriter` returns (``AppliedCorrections`` of the corrections stage)."""

    @property
    def data(self) -> bytes: ...

    @property
    def applied(self) -> tuple[str, ...]: ...

    @property
    def skipped(self) -> tuple[tuple[str, str], ...]: ...


class CorrectionWriter(Protocol):
    """The span writer entry point (``pipeline.stages.corrections.apply_corrections``)."""

    def __call__(
        self,
        data: bytes,
        corrections: Iterable[Correction],
        *,
        artifact_id: str,
        path: str | None = None,
        approve_autofix: bool = False,
        accept_safe: bool = False,
    ) -> AppliedLike: ...


@dataclass(frozen=True, slots=True)
class CorrectedBib:
    """One corrected ``.bib`` file: ``name`` is the export file name, ``applied`` the
    correction ids written, ``skipped`` the ``(correction_id, reason)`` pairs refused."""

    path: str
    name: str
    artifact_id: str
    data: bytes
    applied: tuple[str, ...]
    skipped: tuple[tuple[str, str], ...]

    @property
    def changed(self) -> bool:
        return bool(self.applied)


def corrected_name(path: str) -> str:
    """``refs.bib`` -> ``refs.corrected.bib``; ``lib/a.bib`` -> ``lib/a.corrected.bib``."""
    head, sep, base = path.rpartition("/")
    stem, dot, ext = base.rpartition(".")
    name = f"{stem}.corrected.{ext}" if dot and stem else f"{base}.corrected.bib"
    return f"{head}{sep}{name}"


def bibliography_inputs(report: Report) -> tuple[InputArtifact, ...]:
    """The ``.bib`` inputs of the run, sorted by path."""
    return tuple(
        sorted(
            (a for a in report.manifest.inputs if a.format in BIBLIOGRAPHY_FORMATS),
            key=lambda a: (a.path, a.artifact_id),
        )
    )


def corrected_bibs(
    report: Report,
    sources: Mapping[str, bytes],
    writer: CorrectionWriter,
    *,
    approve_autofix: bool = True,
    accept_safe: bool = False,
) -> tuple[CorrectedBib, ...]:
    """The corrected bytes of every ``.bib`` input.

    ``sources`` maps ``artifact_id`` to the input bytes the run analysed; bytes whose hash is
    not the artifact id are refused (``ValueError``): corrections are computed against exact
    spans and must never be written into a file that has changed since. A file without an
    accepted correction is returned unchanged."""
    out: list[CorrectedBib] = []
    for artifact in bibliography_inputs(report):
        data = sources.get(artifact.artifact_id)
        if data is None:
            raise ValueError(f"the bytes of {artifact.path} are needed to write its corrected copy")
        if sha256_hex(data) != artifact.artifact_id:
            raise ValueError(f"{artifact.path} changed after the run; run the analysis again")
        applied = writer(
            data,
            report.result.corrections,
            artifact_id=artifact.artifact_id,
            path=artifact.path,
            approve_autofix=approve_autofix,
            accept_safe=accept_safe,
        )
        out.append(
            CorrectedBib(
                path=artifact.path,
                name=corrected_name(artifact.path),
                artifact_id=artifact.artifact_id,
                data=applied.data,
                applied=tuple(applied.applied),
                skipped=tuple(applied.skipped),
            )
        )
    return tuple(out)


# --------------------------------------------------------------------------- bib-extracted
def extracted_entries(report: Report) -> tuple[ExtractedBibEntry, ...]:
    """The extracted records of the run as export entries (keys made unique within the run:
    the record's key, else the aligned ``.bib`` entry's key, else a generated one)."""
    result = report.result
    document = Document(artifacts=report.manifest.inputs, records=result.records)
    return extracted_bib_entries(document, result.record_links)


class _KeyRegistry:
    """Keys already written to one export file (compared case-insensitively, like BibTeX)."""

    def __init__(self) -> None:
        self.used: set[str] = set()

    def claim(self, key: str) -> tuple[str, bool]:
        base = _safe_key(key)
        candidate, n = base, 1
        while candidate.casefold() in self.used:
            n += 1
            candidate = f"{base}_{n}"
        self.used.add(candidate.casefold())
        return candidate, candidate != key


def _extracted_block(
    entry: ExtractedBibEntry,
    record: BibRecord,
    keys: _KeyRegistry,
    *,
    header: str,
    extra_lines: Sequence[str] = (),
) -> str:
    key, renamed = keys.claim(entry.key)
    lowest = _min_confidence(entry)
    lines = [
        f"source: {describe_location(record.location)} ({_SOURCE_NAMES.get(record.source_format.value, '')})",
    ]
    if record.label is not None:
        lines.append(f"printed label: {record.label}")
    lines.append(f"key: {_KEY_SOURCES[entry.key_source]}")
    if renamed:
        lines.append(f"key {entry.key} is used by an earlier entry of this file; written as {key}")
    conf = f"confidence: {entry.confidence.value}"
    if entry.reasons:
        conf += " (" + ", ".join(entry.reasons) + ")"
    lines.append(conf)
    lines.extend(_annotation_line(a) for a in entry.annotations)
    lines.extend(extra_lines)
    lines.append(f"text: {record.raw_text}")
    fields = [(name, _raw_value(name, value)) for name, value in entry.fields]
    fields.append((CONFIDENCE_FIELD, "{" + lowest.value + "}"))
    return comment_block(f"{header} {record.record_id}", lines) + _format_entry(entry.entry_type, key, fields)


def bib_extracted(report: Report, *, min_confidence: Confidence | None = None, below: bool = False) -> bytes:
    """The ``bib-extracted`` export (UTF-8): a header comment, then one annotated entry per
    extracted record in record order.

    With ``min_confidence`` only part of the entries is written: those whose entry and fields
    all reach the threshold, or, with ``below``, the others
    (:meth:`~citeproof.core.consistency.alignment.ExtractedBibEntry.review_required`). Both
    parts together hold every extracted entry; without ``min_confidence`` the output is the
    complete export."""
    entries = extracted_entries(report)
    if min_confidence is not None:
        entries = tuple(e for e in entries if e.review_required(min_confidence) == below)
    records = {r.record_id: r for r in report.result.records}
    keys = _KeyRegistry()
    selection: tuple[str, ...] = ()
    if min_confidence is not None:
        selection = (
            (
                f"selection: entries below {min_confidence.value} confidence (entry or any field);",
                "review each one before using it.",
            )
            if below
            else (
                f"selection: entries at or above {min_confidence.value} confidence (entry and every field)",
            )
        )
    parts = [
        comment_block(
            "CiteProof extracted bibliography",
            (
                "These entries were read from a PDF reference list, a .bbl file or a thebibliography",
                "environment by a deterministic parser. They are NOT verified records: check every",
                "field against the publication before using an entry.",
                f"{CONFIDENCE_FIELD} is the lowest confidence of the entry and its fields",
                "(exact, high, medium, low, unknown); the comment before each entry gives the reasons.",
                *selection,
                f"run result: {report.manifest.result_hash}",
                f"extracted entries: {len(entries)}",
            ),
        )
    ]
    for entry in entries:
        parts.append("\n" + _extracted_block(entry, records[entry.record_id], keys, header="extracted"))
    return "".join(parts).encode("utf-8")


def reference_list_bib(
    report: Report, records: Sequence[BibRecord], notes: Mapping[str, Sequence[str]]
) -> bytes:
    """``references.bib`` of a plain-text reference list (UTF-8): the ``records`` (the list's
    references in list order, with the corrections of the corrected list already written into
    their fields) as annotated entries like ``bib-extracted``. Keys are generated from the
    first author's family name, the year and the first title word, made unique in list order
    (``a``, ``b``, ... suffixes), so the same list always gets the same keys. ``notes`` adds
    lines to the comment of a record (what was changed, and why a reference was not read)."""
    document = Document(artifacts=report.manifest.inputs, records=tuple(records))
    entries = extracted_bib_entries(document)
    by_id = {r.record_id: r for r in records}
    keys = _KeyRegistry()
    parts = [
        comment_block(
            "CiteProof reference list",
            (
                "These entries were read from a plain-text reference list by a deterministic parser.",
                "Details found to differ in the registries are written in as in the corrected list;",
                "every other value is the text as read. Check every entry before using it.",
                f"{CONFIDENCE_FIELD} is the lowest confidence of the entry and its fields",
                "(exact, high, medium, low, unknown); the comment before each entry gives the reasons.",
                f"run result: {report.manifest.result_hash}",
                f"entries: {len(entries)}",
            ),
        )
    ]
    for entry in entries:
        record = by_id[entry.record_id]
        parts.append(
            "\n"
            + _extracted_block(
                entry, record, keys, header="reference", extra_lines=tuple(notes.get(record.record_id, ()))
            )
        )
    return "".join(parts).encode("utf-8")


# --------------------------------------------------------------------------- bib-review
def _issue_line(issue: Issue) -> str:
    return f"finding {issue.rule_id} ({issue.severity.value}): {issue.message}"


def _source(correction: Correction) -> str:
    ref = correction.diffs[0].evidence[0]
    return f"from {ref.provider}, evidence {ref.evidence_id[:12]}"


def _correction_lines(correction: Correction) -> list[str]:
    if correction.kind is CorrectionKind.FILL:
        d = correction.diffs[0]
        return [
            f"pending added field {correction.correction_id[:12]} ({correction.mode.value})",
            f"  add {d.field} = {d.after} ({_source(correction)})",
        ]
    head = f"pending correction {correction.correction_id[:12]} ({correction.mode.value})"
    lines = [head]
    for d in correction.diffs:
        if d.op is DiffOp.ADD:
            lines.append(f"  add {d.field} = {d.after}")
        elif d.op is DiffOp.REMOVE:
            lines.append(f"  remove {d.field} = {d.before}")
        else:
            lines.append(f"  change {d.field}: {d.before} -> {d.after}")
    return lines


def _verbatim_entry(record: BibRecord) -> str:
    text = record.raw_text
    return text if text.endswith("\n") else text + "\n"


def _added_lines(correction: Correction) -> list[str]:
    d = correction.diffs[0]
    return [f"added field {d.field} = {d.after} ({_source(correction)}): check it"]


def review_rows(report: Report, written: Iterable[str]) -> tuple[ReviewRequired, ...]:
    """The review rows of the run with the reasons that come from corrections recomputed as
    if the corrections ``written`` were approved (:func:`correction_review_reasons`): a fill
    the corrected copy writes is ``fill:added``, never ``fill:pending``. Sorted by record."""
    done = set(written)
    result = report.result
    records = {r.record_id: r for r in result.records}
    current = [
        c.model_copy(update={"state": ApprovalState.APPROVED})
        if c.correction_id in done and c.state is ApprovalState.PROPOSED
        else c
        for c in result.corrections
    ]
    reasons: dict[str, set[str]] = {
        r.record_id: {x for x in r.reasons if x not in CORRECTION_REASONS} for r in result.review_required
    }
    for record_id, reason in correction_review_reasons(current):
        if record_id in records:
            reasons.setdefault(record_id, set()).add(reason)
    return tuple(
        ReviewRequired(record_id=rid, key=records[rid].key, reasons=tuple(sorted(found)))
        for rid, found in sorted(reasons.items(), key=lambda kv: record_sort_key(kv[0]))
        if found and rid in records
    )


def bib_review(report: Report, *, applied: Iterable[str] | None = None) -> bytes:
    """The ``bib-review`` export (UTF-8): every review-required entry with its reasons,
    findings, pending corrections and added fields, in record order.

    ``applied`` are the ids of the corrections the corrected copies write; without it, the
    approved ones. A fill among them lists its entry with ``fill:added`` and the value,
    registry and evidence id of each added field.

    ``.bib`` entries are copied exactly as written (``@string`` macros they use are named in
    the comment, as their definitions stay in the source file); extracted records are written
    as in ``bib-extracted``."""
    result = report.result
    written = (
        set(applied)
        if applied is not None
        else {c.correction_id for c in result.corrections if c.state is ApprovalState.APPROVED}
    )
    records = {r.record_id: r for r in result.records}
    extracted = {e.record_id: e for e in extracted_entries(report)}
    issues: dict[str, list[Issue]] = {}
    for issue in result.issues:
        suppressed = bool(issue.suppressions)
        if issue.record_id is not None and not suppressed:
            issues.setdefault(issue.record_id, []).append(issue)
    pending: dict[str, list[Correction]] = {}
    added: dict[str, list[Correction]] = {}
    for c in result.corrections:
        if c.correction_id in written:
            if c.kind is CorrectionKind.FILL:
                added.setdefault(c.record_id, []).append(c)
            continue
        if c.state is ApprovalState.PROPOSED and c.mode is CorrectionMode.SUGGEST:
            targets = {c.record_id} | {d.effective_target for d in c.diffs}
            for target in sorted(targets):
                pending.setdefault(target, []).append(c)
    rows = review_rows(report, written)
    keys = _KeyRegistry()
    parts = [
        comment_block(
            "CiteProof review-required bibliography",
            (
                "Each entry below needs a decision by a person. The comment before an entry lists",
                "why (reason codes), the findings reported for it and the corrections waiting for",
                "approval. Entries are copied as written; nothing in them has been changed.",
                f"run result: {report.manifest.result_hash}",
                f"entries: {len(rows)}",
            ),
        )
    ]
    for row in rows:
        record = records.get(row.record_id)
        if record is None:
            raise ValueError(f"review-required record {row.record_id} is not in the result")
        lines = ["reasons: " + "; ".join(row.reasons)]
        lines.extend(
            _issue_line(i)
            for i in sorted(issues.get(row.record_id, ()), key=lambda i: (i.rule_id, i.fingerprints.identity))
        )
        for c in sorted(pending.get(row.record_id, ()), key=lambda c: c.correction_id):
            lines.extend(_correction_lines(c))
        for c in sorted(added.get(row.record_id, ()), key=lambda c: (c.diffs[0].field, c.correction_id)):
            lines.extend(_added_lines(c))
        entry = extracted.get(row.record_id)
        if entry is not None:
            parts.append("\n" + _extracted_block(entry, record, keys, header="review", extra_lines=lines))
            continue
        if record.key is not None:
            keys.claim(record.key)
        macros = sorted({m for fv in record.fields.values() for m in fv.macro_refs})
        head = [f"source: {describe_location(record.location)}", *lines]
        if macros:
            head.append("uses macros defined in the source file: " + ", ".join(macros))
        title = f"review {row.key or record.record_id}"
        parts.append("\n" + comment_block(title, head) + _verbatim_entry(record))
    return "".join(parts).encode("utf-8", "surrogateescape")


def with_decisions(report: Report, decisions: Mapping[str, ApprovalState]) -> Report:
    """``report`` with the states of its corrections taken from ``decisions`` (every decision
    stored in the project now; a correction without one is ``proposed``), the review rows
    recomputed accordingly, and a manifest whose ``state.approvals_sha256`` and ``result_hash``
    describe that content. Nothing else changes."""
    result = report.result
    corrections = tuple(
        c
        if decisions.get(c.correction_id, ApprovalState.PROPOSED) is c.state
        else c.model_copy(update={"state": decisions.get(c.correction_id, ApprovalState.PROPOSED)})
        for c in result.corrections
    )
    staged = report.model_copy(update={"result": result.model_copy(update={"corrections": corrections})})
    new_result = staged.result.model_copy(update={"review_required": review_rows(staged, ())})
    state = report.manifest.state.model_copy(
        update={"approvals_sha256": canonical_sha256(sorted([cid, s.value] for cid, s in decisions.items()))}
    )
    manifest = report.manifest.model_copy(update={"state": state, "result_hash": new_result.content_hash()})
    return Report(manifest=manifest, result=new_result, rules=report.rules)


# --------------------------------------------------------------------------- migration map
def migration_map(report: Report) -> KeyMigrationMap:
    """The run's key migration map, or an empty one when no key migrates. The map names the
    run's evidence snapshot (the duplicate stage runs before the snapshot is sealed)."""
    manifest = report.manifest
    found = report.result.key_migration_map
    if found is not None:
        if found.snapshot_id is None and manifest.snapshot_id is not None:
            data = found.model_dump(mode="json", by_alias=True)
            return KeyMigrationMap.model_validate({**data, "snapshot_id": manifest.snapshot_id})
        return found
    return KeyMigrationMap(
        tool_version=manifest.versions.citeproof,
        config_hash=manifest.config_hash,
        snapshot_id=manifest.snapshot_id,
        migrations=(),
    )


def migration_map_json(report: Report) -> bytes:
    """Canonical JSON of :func:`migration_map` (``KeyMigrationMap.model_validate_json`` reads it)."""
    return migration_map(report).export_json()


def migration_map_csv(report: Report) -> bytes:
    """The migrations as CSV (:data:`MIGRATION_CSV_COLUMNS`), one row per ``from`` key."""
    rows = (
        (
            m.from_key,
            m.to_key,
            m.cls.value,
            m.group_id,
            m.from_record_id,
            m.key_comparison,
            ";".join(sorted({e.evidence_id for e in m.evidence})),
        )
        for m in migration_map(report).migrations
    )
    return csv_bytes(MIGRATION_CSV_COLUMNS, rows)


# --------------------------------------------------------------------------- all exports
def export_files(
    report: Report,
    kinds: Iterable[str],
    *,
    sources: Mapping[str, bytes] | None = None,
    writer: CorrectionWriter | None = None,
    approve_autofix: bool = True,
) -> dict[str, bytes]:
    """File name -> bytes for the requested export ``kinds`` (:data:`EXPORT_KINDS`).

    ``bib-corrected`` needs ``sources`` and ``writer`` (see :func:`corrected_bibs`);
    ``migration-map`` gives both the JSON and the CSV file. Unknown kinds raise ``ValueError``."""
    wanted = sorted(set(kinds))
    unknown = [k for k in wanted if k not in EXPORT_KINDS]
    if unknown:
        raise ValueError(f"unknown export kind(s): {', '.join(unknown)}")
    files: dict[str, bytes] = {}
    for kind in wanted:
        if kind == "bib-corrected":
            if sources is None or writer is None:
                raise ValueError("bib-corrected needs the input bytes and the span writer")
            for bib in corrected_bibs(report, sources, writer, approve_autofix=approve_autofix):
                files[bib.name] = bib.data
        elif kind == "bib-extracted":
            files[_FILE_NAMES[kind]] = bib_extracted(report)
        elif kind == "bib-review":
            files[_FILE_NAMES[kind]] = bib_review(report)
        else:
            files[_FILE_NAMES["migration-map"]] = migration_map_json(report)
            files[_FILE_NAMES["migration-map-csv"]] = migration_map_csv(report)
    return dict(sorted(files.items()))
