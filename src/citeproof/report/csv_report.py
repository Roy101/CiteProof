"""CSV exports (references/verdicts, issues, duplicates, metrics) with fixed column order, RFC
4180, UTF-8.

Every file has the same shape:

1. A header comment: lines starting with ``#`` that identify the run (file kind and column
   version, result hash, config hash, rules hash, state hashes, style hash, snapshot id,
   ``as_of_date`` and software versions). Comment values never contain a comma, a double
   quote or a line break, so a plain ``csv.reader`` sees each comment line as a one-field row
   and :func:`read_csv` can split them off reliably.
2. One header row with the fixed column names of the file (:data:`COLUMNS`).
3. One row per item, in a stable total order.

Records are terminated by CRLF and fields are quoted only when needed (RFC 4180); the
encoding is UTF-8 without a byte-order mark. Empty cells stand for "no value". Multi-valued
cells are joined with ``"; "``. Bibliographic text, file names and PDF page labels come from
user files and registries, so every text cell that a spreadsheet would read as a formula (it
starts with ``=``, ``+``, ``-``, ``@``, a tab or a carriage return and is not a plain number)
is prefixed with an apostrophe (:func:`formula_guard`, shared by every CSV export); integers
are written as plain numbers and are never prefixed.
"""

from __future__ import annotations

import csv
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from citeproof.model.duplicates import DuplicateGroup
from citeproof.model.enums import BaselineState, Outcome, Severity
from citeproof.model.issue import Issue
from citeproof.model.manifest import Report, RunManifest
from citeproof.model.matching import MatchResult
from citeproof.model.metrics import MetricValue
from citeproof.model.record import BibRecord, record_sort_key
from citeproof.model.verdict import VerificationResult
from citeproof.report.textsafe import escape_direction

__all__ = [
    "COLUMNS",
    "CSV_FILES",
    "CsvTable",
    "csv_reports",
    "duplicates_csv",
    "formula_guard",
    "issues_csv",
    "manifest_header",
    "metrics_breakdown_csv",
    "metrics_csv",
    "read_csv",
    "references_csv",
    "related_csv",
]

#: Version of the column layout; bumped when a column is added, removed or reordered.
CSV_LAYOUT_VERSION: Final = 1
_LINE_END: Final = "\r\n"
_SEP: Final = "; "
_FORMULA_START: Final = ("=", "+", "-", "@", "\t", "\r")
_PLAIN_NUMBER: Final = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")

#: Fixed column order of every CSV file.
COLUMNS: Final[Mapping[str, tuple[str, ...]]] = {
    "references.csv": (
        "record_id",
        "path",
        "ordinal",
        "line",
        "source_format",
        "key",
        "label",
        "entry_type",
        "title",
        "first_author",
        "author_count",
        "year",
        "doi",
        "arxiv",
        "verdict",
        "work_kind",
        "matched_work",
        "match_decision",
        "match_weight",
        "field_differences",
        "providers_found",
        "providers_not_found",
        "providers_unavailable",
        "retraction_status",
        "errors",
        "warnings",
        "infos",
        "duplicate_group",
        "duplicate_class",
        "review_required",
    ),
    "issues.csv": (
        "rule_id",
        "rule_version",
        "severity",
        "category",
        "path",
        "line",
        "column",
        "pdf_page",
        "page_label",
        "key",
        "field",
        "message",
        "original",
        "expected",
        "correction_policy",
        "correction_id",
        "evidence_count",
        "baseline_state",
        "suppressed",
        "record_id",
        "logical_key",
        "fingerprint_identity",
        "fingerprint_value",
    ),
    "duplicates.csv": (
        "group_id",
        "class",
        "record_id",
        "key",
        "path",
        "line",
        "canonical",
        "migrate_to",
        "citation_count",
        "triggered_rule_ids",
    ),
    "related.csv": ("a", "a_key", "b", "b_key", "kind", "direction", "rule_ids", "evidence_count"),
    "metrics.csv": (
        "key",
        "version",
        "population",
        "stratum",
        "kind",
        "numerator",
        "denominator",
        "value",
        "excluded_unknown",
        "not_applicable",
    ),
    "metrics_breakdown.csv": ("key", "population", "stratum", "bucket", "count"),
}

Cell = str | int | None


# --------------------------------------------------------------------------------------- header
def _clean(value: str) -> str:
    """A comment value that cannot break the CSV structure (no comma, quote or line break)."""
    return "".join("_" if ch in ',"' or ord(ch) < 0x20 or ord(ch) == 0x7F else ch for ch in value)


def _pairs(mapping: Mapping[str, str], sep: str) -> str:
    return " ".join(f"{k}{sep}{mapping[k]}" for k in sorted(mapping)) or "none"


def manifest_header(manifest: RunManifest) -> tuple[tuple[str, str], ...]:
    """The run identity as ordered ``(name, value)`` pairs (shared by the CSV and diff headers)."""
    v = manifest.versions
    style = (
        f"{manifest.style.kind.value}:{manifest.style.name} sha256={manifest.style.sha256}"
        if manifest.style is not None
        else "none"
    )
    engines = " ".join(f"{e.name}=={e.version}" for e in sorted(v.engines, key=lambda e: (e.name, e.version)))
    pairs = (
        ("citeproof", v.citeproof),
        ("command", manifest.command),
        ("result_hash", manifest.result_hash),
        ("config_hash", manifest.config_hash),
        ("rules_hash", manifest.rules_hash),
        ("suppressions_sha256", manifest.state.suppressions_sha256),
        ("baseline_sha256", manifest.state.baseline_sha256),
        ("approvals_sha256", manifest.state.approvals_sha256),
        ("style", style),
        ("snapshot_id", manifest.snapshot_id),
        ("as_of_date", manifest.as_of_date),
        ("python", v.python),
        ("unicodedata", v.unicodedata),
        ("packages", _pairs(v.packages, "==")),
        ("engines", engines or "none"),
        ("plugins", _pairs(v.plugins, "==")),
        ("data", _pairs(v.data, "=")),
        ("datasets", _pairs(v.datasets, "=")),
    )
    return tuple((name, _clean(value)) for name, value in pairs)


# --------------------------------------------------------------------------------------- writer
class _Buffer:
    """Minimal text sink for ``csv.writer`` (collects the written pieces in memory)."""

    def __init__(self) -> None:
        self._parts: list[str] = []

    def write(self, text: str) -> int:
        self._parts.append(text)
        return len(text)

    def getvalue(self) -> str:
        return "".join(self._parts)


def _physical_lines(text: str) -> list[str]:
    """Split at ``\n`` only, keeping terminators (quoted fields may span several lines)."""
    parts = text.split("\n")
    lines = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def formula_guard(value: str) -> str:
    """``value`` with an apostrophe in front when a spreadsheet would read it as a formula
    (it starts with ``=``, ``+``, ``-``, ``@``, a tab or a carriage return and is not a plain
    number such as ``-3`` or ``-0.5``)."""
    if value.startswith(_FORMULA_START) and _PLAIN_NUMBER.fullmatch(value) is None:
        return "'" + value
    return value


def _cell(column: str, value: Cell) -> str:
    del column  # every text column is guarded (file names and page labels are user text too)
    if value is None:
        return ""
    if isinstance(value, int):
        return str(value)
    return formula_guard(escape_direction(value))


def _write(name: str, manifest: RunManifest, rows: Iterable[Sequence[Cell]]) -> bytes:
    columns = COLUMNS[name]
    buf = _Buffer()
    buf.write(f"# citeproof {name} layout {CSV_LAYOUT_VERSION}{_LINE_END}")
    for key, value in manifest_header(manifest):
        buf.write(f"# {key}: {value}{_LINE_END}")
    writer = csv.writer(buf, lineterminator=_LINE_END, quoting=csv.QUOTE_MINIMAL, strict=True)
    writer.writerow(columns)
    for row in rows:
        if len(row) != len(columns):
            raise ValueError(f"{name}: row has {len(row)} cells, expected {len(columns)}")
        writer.writerow([_cell(c, v) for c, v in zip(columns, row, strict=True)])
    return buf.getvalue().encode("utf-8")


# --------------------------------------------------------------------------------------- helpers
def _paths(report: Report) -> dict[str, str]:
    return {a.artifact_id: a.path for a in report.manifest.inputs}


def _record_path(record: BibRecord, paths: Mapping[str, str]) -> str | None:
    return record.location.path or paths.get(record.artifact_id)


def _text(record: BibRecord, name: str) -> str | None:
    fv = record.fields.get(name) or record.inherited.get(name)
    if fv is None:
        return None
    return fv.value if fv.value is not None else fv.raw


#: Providers whose record id is the record's own DOI (a registry of record).
_DOI_REGISTRIES: Final = ("crossref:", "datacite:")


def matched_work(best: MatchResult) -> str:
    """The ``matched_work`` cell: the DOI of the matched record when it is a registry record of
    its own DOI, else the work cluster id. A cluster may hold several versions (an aggregator
    that merged the preprint and the article), and its id is its smallest key, so a cited
    article would otherwise be shown by its preprint's arXiv id."""
    for prefix in _DOI_REGISTRIES:
        if best.candidate_id.startswith(prefix):
            doi = best.candidate_id[len(prefix) :]
            if doi.startswith("10.") and not doi.casefold().startswith("10.48550/arxiv."):
                return f"doi:{doi}"
    return best.work_cluster_id


def _first_author(record: BibRecord) -> str | None:
    if not record.authors:
        return None
    p = record.authors[0]
    if p.literal:
        return p.literal
    if p.family:
        return " ".join(part for part in (p.von, p.family) if part)
    return p.raw


def _active(issue: Issue) -> bool:
    """Counted in summaries: not suppressed and not a baseline 'absent' record."""
    return not issue.suppressions and issue.baseline_state is not BaselineState.ABSENT


def _join(values: Iterable[str]) -> str | None:
    items = list(values)
    return _SEP.join(items) if items else None


def _yes_no(flag: bool) -> str:
    return "yes" if flag else "no"


# --------------------------------------------------------------------------------------- files
def references_csv(report: Report) -> bytes:
    """One row per record: identity, main fields, verdict, provider coverage and issue counts."""
    result = report.result
    paths = _paths(report)
    verifications: dict[str, VerificationResult] = {v.record_id: v for v in result.verifications}
    counts: Counter[tuple[str, Severity]] = Counter(
        (i.record_id, i.severity) for i in result.issues if i.record_id is not None and _active(i)
    )
    groups: dict[str, DuplicateGroup] = {m.record_id: g for g in result.duplicate_groups for m in g.members}
    review = {r.record_id: r.reasons for r in result.review_required}

    def sort_key(r: BibRecord) -> tuple[str, int, str]:
        return (_record_path(r, paths) or "", r.ordinal, r.record_id)

    rows: list[list[Cell]] = []
    for rec in sorted(result.records, key=sort_key):
        ver = verifications.get(rec.record_id)
        best = ver.best_match if ver is not None else None
        coverage = ver.coverage if ver is not None else ()
        group = groups.get(rec.record_id)
        rid = rec.record_id
        rows.append(
            [
                rid,
                _record_path(rec, paths),
                rec.ordinal,
                rec.location.line,
                rec.source_format.value,
                rec.key,
                rec.label,
                rec.entry_type,
                _text(rec, "title"),
                _first_author(rec),
                len(rec.authors),
                rec.issued.year if rec.issued is not None else None,
                rec.identifiers.doi,
                rec.identifiers.arxiv,
                ver.verdict.value if ver is not None else None,
                ver.work_kind.value if ver is not None else None,
                matched_work(best) if best is not None else None,
                best.decision.value if best is not None else None,
                best.total_weight if best is not None else None,
                len(ver.field_differences) if ver is not None else None,
                _join(sorted(c.provider for c in coverage if c.outcome is Outcome.FOUND)),
                _join(sorted(c.provider for c in coverage if c.outcome is Outcome.NOT_FOUND)),
                _join(sorted(c.provider for c in coverage if c.outcome is Outcome.UNAVAILABLE)),
                ver.retraction.status.value if ver is not None else None,
                counts[(rid, Severity.ERROR)],
                counts[(rid, Severity.WARNING)],
                counts[(rid, Severity.INFO)],
                group.group_id if group is not None else None,
                group.cls.value if group is not None else None,
                _join(review[rid]) if rid in review else None,
            ]
        )
    return _write("references.csv", report.manifest, rows)


def issues_csv(report: Report) -> bytes:
    """One row per issue in the report's canonical issue order (location, rule, fingerprints)."""
    rows: list[list[Cell]] = []
    for i in report.result.issues:
        loc = i.location
        rows.append(
            [
                i.rule_id,
                i.rule_version,
                i.severity.value,
                i.category.value,
                loc.path if loc else None,
                loc.line if loc else None,
                loc.column if loc else None,
                loc.pdf_page if loc else None,
                loc.page_label if loc else None,
                i.key,
                i.field,
                i.message,
                i.original,
                i.expected,
                i.correction_policy.value,
                i.fix.correction_id if i.fix is not None else None,
                len(i.evidence),
                i.baseline_state.value if i.baseline_state is not None else None,
                None if i.suppressions is None else _yes_no(bool(i.suppressions)),
                i.record_id,
                i.logical_key,
                i.fingerprints.identity,
                i.fingerprints.value,
            ]
        )
    return _write("issues.csv", report.manifest, rows)


def duplicates_csv(report: Report) -> bytes:
    """One row per member of each duplicate group, with the key it would migrate to."""
    result = report.result
    paths = _paths(report)
    records = {r.record_id: r for r in result.records}
    rows: list[list[Cell]] = []
    for g in result.duplicate_groups:
        targets = {m.from_record_id: m.to_key for m in g.key_migrations}
        for m in sorted(g.members, key=lambda m: record_sort_key(m.record_id)):
            rec = records.get(m.record_id)
            rows.append(
                [
                    g.group_id,
                    g.cls.value,
                    m.record_id,
                    m.key,
                    _record_path(rec, paths) if rec is not None else None,
                    rec.location.line if rec is not None else None,
                    _yes_no(m.record_id == g.canonical_record_id),
                    targets.get(m.record_id),
                    m.citation_count,
                    _join(g.triggered_rule_ids),
                ]
            )
    return _write("duplicates.csv", report.manifest, rows)


def related_csv(report: Report) -> bytes:
    """One row per related-work link (preprint, extended version, erratum, ...)."""
    result = report.result
    keys = {r.record_id: r.key for r in result.records}
    group_keys = {
        f"group:{g.group_id}": next((m.key for m in g.members if m.record_id == g.canonical_record_id), None)
        for g in result.duplicate_groups
    }
    rows: list[list[Cell]] = [
        [
            li.a,
            keys.get(li.a, group_keys.get(li.a)),
            li.b,
            keys.get(li.b, group_keys.get(li.b)),
            li.kind.value,
            li.direction,
            _join(li.rule_ids),
            len(li.evidence),
        ]
        for li in result.related_links
    ]
    return _write("related.csv", report.manifest, rows)


def metrics_csv(report: Report) -> bytes:
    """One row per metric value (docs/STATISTICS.md section 6 column set)."""
    rows: list[list[Cell]] = [
        [
            m.key,
            m.version,
            m.population.value,
            m.stratum,
            m.kind,
            m.numerator,
            m.denominator,
            m.value,
            m.excluded_unknown,
            m.not_applicable,
        ]
        for m in report.result.metrics
    ]
    return _write("metrics.csv", report.manifest, rows)


def metrics_breakdown_csv(report: Report) -> bytes:
    """Distribution buckets, one row per bucket, buckets sorted within each metric value."""

    def rows_of(m: MetricValue) -> list[list[Cell]]:
        return [[m.key, m.population.value, m.stratum, b, m.breakdown[b]] for b in sorted(m.breakdown)]

    rows = [row for m in report.result.metrics for row in rows_of(m)]
    return _write("metrics_breakdown.csv", report.manifest, rows)


#: Every CSV file and the function that writes it.
CSV_FILES: Final[Mapping[str, Callable[[Report], bytes]]] = {
    "duplicates.csv": duplicates_csv,
    "issues.csv": issues_csv,
    "metrics.csv": metrics_csv,
    "metrics_breakdown.csv": metrics_breakdown_csv,
    "references.csv": references_csv,
    "related.csv": related_csv,
}


def csv_reports(report: Report) -> dict[str, bytes]:
    """All CSV files of a report, keyed by file name (sorted)."""
    return {name: CSV_FILES[name](report) for name in sorted(CSV_FILES)}


# --------------------------------------------------------------------------------------- reader
@dataclass(frozen=True, slots=True)
class CsvTable:
    """A parsed CiteProof CSV file: header comment, column names and rows (all strings)."""

    comments: tuple[tuple[str, str], ...]
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]

    def comment(self, name: str) -> str | None:
        return next((v for k, v in self.comments if k == name), None)

    def dicts(self) -> list[dict[str, str]]:
        return [dict(zip(self.columns, row, strict=True)) for row in self.rows]


def read_csv(data: bytes) -> CsvTable:
    """Parse a file written by this module (header comment lines, then RFC 4180 records)."""
    text = data.decode("utf-8")
    comments: list[tuple[str, str]] = []
    pos = 0
    while text.startswith("#", pos):
        end = text.find(_LINE_END, pos)
        if end < 0:
            raise ValueError("unterminated header comment line")
        line = text[pos + 1 : end].strip()
        name, sep, value = line.partition(": ")
        comments.append((name, value) if sep else ("", line))
        pos = end + len(_LINE_END)
    reader = csv.reader(_physical_lines(text[pos:]), strict=True)
    rows = [tuple(r) for r in reader]
    if not rows:
        raise ValueError("missing CSV header row")
    columns, body = rows[0], rows[1:]
    for n, row in enumerate(body, start=1):
        if len(row) != len(columns):
            raise ValueError(f"row {n} has {len(row)} cells, expected {len(columns)}")
    return CsvTable(comments=tuple(comments), columns=columns, rows=tuple(body))
