r"""Conversion of the Badalova & Mayr dataset into suite ``X`` (EVALUATION.md section 2.13).

Pure: bytes in, bytes out. The steps are:

1. **Integrity.** The Zenodo record metadata (id, DOI, version, publication date, licence,
   file list and sizes) and the downloaded bytes (size and SHA-256) are compared with the
   pins of :mod:`citeproof_bench.external.pins`. Every difference is listed; any difference
   stops the conversion (:class:`IntegrityError`). A licence outside the allow-list stops it
   as well.
2. **Parsing.** The CSV (UTF-8 with a BOM) is read with the standard ``csv`` module. The
   header, the label vocabulary, the tool vocabulary, the uniqueness of
   ``(document_id, reference_number)`` and the per-document label counts are checked.
3. **One ``thebibliography`` ``.bbl`` per document.** Each item is ``\bibitem{P1_R1}``,
   built from the document id and the reference number, which do not encode the label.
   The reference string, with trailing whitespace stripped, is LaTeX-escaped (``\``, ``{``,
   ``}``, ``$`` and the specials of :mod:`citeproof.core.corrections.protect`, then non-ASCII
   characters with the renderer's :func:`citeproof.render.bibtex.latex_escape`) and every
   ``http(s)://`` URL is wrapped in ``\url{}``. The strings are otherwise unchanged, including
   the encoding damage present in the source CSV.
4. **Gold JSONL** with the authors' labels unchanged and the six tools' flags.
5. **Baseline**: each tool's TP/TN/FP/FN, recall and FP rate on ``verified``, computed
   from the labels and flags and compared with the published table.
6. **NOTICE and MANIFEST** (attribution, the changes made, SHA-256 of every output).

Every output is deterministic: the same input bytes give byte-identical files.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from citeproof.core.corrections.protect import escape_specials, escape_text_specials
from citeproof.render.bibtex import latex_escape
from citeproof_bench.external.models import (
    BM_GOLD_CLASSES,
    BaselineRow,
    ExternalGoldReference,
    ExternalProvenance,
    Rate,
)
from citeproof_bench.external.pins import LICENCE_ALLOW_LIST, TOOLS, PinnedRecord

__all__ = [
    "BASELINE_FILE",
    "CONVERTER",
    "CSV_COLUMNS",
    "GOLD_FILE",
    "MANIFEST_FILE",
    "NOTICE_FILE",
    "BmRow",
    "Conversion",
    "IntegrityError",
    "baseline",
    "baseline_differences",
    "baseline_markdown",
    "bbl_name",
    "check_counts",
    "check_file",
    "check_record",
    "convert",
    "escape_reference",
    "gold_records",
    "load_gold",
    "parse_csv",
    "rate",
    "sha256_hex",
    "title_confidence",
]

#: Converter id recorded in every gold item and in the manifest; bump on any output change.
CONVERTER: Final = "citeproof_bench.external.badalova_mayr@1"
GOLD_FILE: Final = "badalova-mayr.gold.jsonl"
BASELINE_FILE: Final = "baseline.json"
NOTICE_FILE: Final = "NOTICE"
MANIFEST_FILE: Final = "MANIFEST.json"

CSV_COLUMNS: Final[tuple[str, ...]] = (
    "document_id",
    "document_title",
    "document_url",
    "document_venue",
    "document_year",
    "reference_number",
    "reference",
    "manual_label",
    *(column for _, column in TOOLS),
)

_BOM: Final = b"\xef\xbb\xbf"
_DOC_RE: Final = re.compile(r"^P[1-9][0-9]*$")
_REFNUM_RE: Final = re.compile(r"^R([1-9][0-9]*)$")
_TOOL_VALUES: Final = {"flagged": True, "not_flagged": False}
_URL_RE: Final = re.compile(r"https?://\S+")
_URL_TRAILING: Final = ".,;:"


class IntegrityError(Exception):
    """The source differs from the pins, or the data breaks a documented invariant.

    ``problems`` lists every difference found, each as one sentence."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems: tuple[str, ...] = tuple(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True, slots=True)
class BmRow:
    """One CSV row (1-based ``row`` counts data rows, the header excluded)."""

    row: int
    document_id: str
    document_title: str
    document_url: str
    document_venue: str
    document_year: str
    reference_number: int
    reference: str
    label: str
    flags: tuple[tuple[str, bool], ...]

    @property
    def key(self) -> str:
        return f"{self.document_id}_R{self.reference_number}"

    @property
    def problematic(self) -> bool:
        return self.label == "problematic"


# -- integrity ------------------------------------------------------------------------------------


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def check_record(record: Mapping[str, Any], pin: PinnedRecord) -> list[str]:
    """Differences between a Zenodo API record (``GET /api/records/<id>``) and ``pin``."""
    problems: list[str] = []
    metadata = record.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}

    def differ(what: str, found: object, expected: object) -> None:
        if found != expected:
            problems.append(f"{what} is {found!r}, expected {expected!r}")

    differ("record id", record.get("id"), pin.record_id)
    differ("DOI", record.get("doi"), pin.doi)
    differ("version", metadata.get("version"), pin.version)
    differ("publication date", metadata.get("publication_date"), pin.publication_date)
    differ("title", metadata.get("title"), pin.title)
    licence = metadata.get("license")
    licence_id = licence.get("id") if isinstance(licence, Mapping) else None
    differ("licence id", licence_id, pin.licence_id)
    if licence_id not in LICENCE_ALLOW_LIST:
        problems.append(f"licence id {licence_id!r} is not on the allow-list {list(LICENCE_ALLOW_LIST)}")
    files = record.get("files")
    listed: dict[str, object] = {}
    if isinstance(files, list):
        for entry in files:
            if isinstance(entry, Mapping) and isinstance(entry.get("key"), str):
                listed[str(entry["key"])] = entry.get("size")
    differ("file list", sorted(listed), sorted(f.name for f in pin.files))
    for pinned in pin.files:
        if pinned.name in listed:
            differ(f"size of {pinned.name}", listed[pinned.name], pinned.size)
    return problems


def check_file(name: str, data: bytes, pin: PinnedRecord) -> list[str]:
    """Differences between downloaded bytes and the pinned size and SHA-256 of ``name``."""
    pinned = next((f for f in pin.files if f.name == name), None)
    if pinned is None:
        return [f"{name} is not a pinned file of record {pin.record_id}"]
    problems: list[str] = []
    if len(data) != pinned.size:
        problems.append(f"{name} has {len(data)} bytes, expected {pinned.size}")
    digest = sha256_hex(data)
    if digest != pinned.sha256:
        problems.append(f"{name} has SHA-256 {digest}, expected {pinned.sha256}")
    return problems


# -- parsing --------------------------------------------------------------------------------------


def parse_csv(data: bytes) -> tuple[BmRow, ...]:
    """The rows of the dataset CSV, sorted by document and reference number.

    The CSV must start with a UTF-8 BOM (as published); the BOM is removed. Raises
    :class:`IntegrityError` on any structural problem."""
    if not data.startswith(_BOM):
        raise IntegrityError(["the CSV does not start with the UTF-8 BOM of the published file"])
    try:
        text = data[len(_BOM) :].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise IntegrityError([f"the CSV is not valid UTF-8 at byte {exc.start + len(_BOM)}"]) from None
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader)
    except StopIteration:
        raise IntegrityError(["the CSV is empty"]) from None
    if tuple(header) != CSV_COLUMNS:
        raise IntegrityError([f"the CSV header is {header!r}, expected {list(CSV_COLUMNS)!r}"])
    problems: list[str] = []
    rows: list[BmRow] = []
    seen: set[tuple[str, int]] = set()
    for index, cells in enumerate(reader, start=1):
        if not cells:
            continue
        if len(cells) != len(CSV_COLUMNS):
            problems.append(f"row {index} has {len(cells)} cells, expected {len(CSV_COLUMNS)}")
            continue
        cell = dict(zip(CSV_COLUMNS, cells, strict=True))
        doc = cell["document_id"]
        num = _REFNUM_RE.match(cell["reference_number"])
        if not _DOC_RE.match(doc):
            problems.append(f"row {index} has document_id {doc!r}")
            continue
        if num is None:
            problems.append(f"row {index} has reference_number {cell['reference_number']!r}")
            continue
        number = int(num.group(1))
        if (doc, number) in seen:
            problems.append(f"row {index} repeats {doc} R{number}")
            continue
        seen.add((doc, number))
        label = cell["manual_label"]
        if label not in BM_GOLD_CLASSES:
            problems.append(f"row {index} has manual_label {label!r}")
            continue
        flags: list[tuple[str, bool]] = []
        for _, column in TOOLS:
            value = cell[column]
            if value not in _TOOL_VALUES:
                problems.append(f"row {index} has {column} {value!r}")
                break
            flags.append((column, _TOOL_VALUES[value]))
        else:
            reference = cell["reference"].rstrip()
            if not reference.strip():
                problems.append(f"row {index} has an empty reference")
                continue
            rows.append(
                BmRow(
                    row=index,
                    document_id=doc,
                    document_title=cell["document_title"].strip(),
                    document_url=cell["document_url"].strip(),
                    document_venue=cell["document_venue"].strip(),
                    document_year=cell["document_year"].strip(),
                    reference_number=number,
                    reference=reference,
                    label=label,
                    flags=tuple(flags),
                )
            )
    if problems:
        raise IntegrityError(problems)
    return tuple(sorted(rows, key=lambda r: (int(r.document_id[1:]), r.reference_number)))


def check_counts(rows: Sequence[BmRow], pin: PinnedRecord) -> list[str]:
    """Differences between the per-document reference and label counts and the pins."""
    problems: list[str] = []
    documents = sorted({r.document_id for r in rows}, key=lambda d: int(d[1:]))
    expected_documents = [d.document_id for d in pin.documents]
    if documents != expected_documents:
        problems.append(f"documents are {documents}, expected {expected_documents}")
    for doc in pin.documents:
        mine = [r for r in rows if r.document_id == doc.document_id]
        found = (len(mine), sum(not r.problematic for r in mine), sum(r.problematic for r in mine))
        expected = (doc.references, doc.verified, doc.problematic)
        if found != expected:
            problems.append(
                f"{doc.document_id} has (references, verified, problematic) = {found}, expected {expected}"
            )
    return problems


# -- LaTeX ----------------------------------------------------------------------------------------


def _escape_text(text: str) -> str:
    r"""Plain text as LaTeX: ``\``, braces and ``$`` first (a ``$`` in a reference string is
    literal, never math), then the shared specials, then non-ASCII with the renderer's
    escaper."""
    out: list[str] = []
    for ch in text:
        if ch == "\\":
            out.append("\\textbackslash{}")
        elif ch in "{}$":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return latex_escape(escape_text_specials(escape_specials("".join(out))))


def _url_span(match: re.Match[str]) -> str:
    url = match.group(0)
    while url:
        if url[-1] in _URL_TRAILING or (url[-1] == ")" and url.count(")") > url.count("(")):
            url = url[:-1]
            continue
        break
    return url


def escape_reference(text: str) -> str:
    r"""A free-text reference string as the LaTeX body of a ``\bibitem``.

    URLs (``http://`` or ``https://`` up to the next whitespace, without trailing
    ``.,;:`` and an unbalanced ``)``) are wrapped in ``\url{}`` verbatim unless they contain a
    brace or a backslash, in which case they are escaped like the rest of the text."""
    out: list[str] = []
    pos = 0
    for m in _URL_RE.finditer(text):
        url = _url_span(m)
        if not url or any(c in url for c in "{}\\"):
            continue
        out.append(_escape_text(text[pos : m.start()]))
        out.append("\\url{" + url + "}")
        pos = m.start() + len(url)
    out.append(_escape_text(text[pos:]))
    return "".join(out)


def bbl_name(document_id: str) -> str:
    return f"{document_id}.bbl"


def _bbl(document_id: str, rows: Sequence[BmRow], pin: PinnedRecord) -> bytes:
    lines = [
        f"% Suite X of the CiteProof benchmark: document {document_id} of the Badalova and Mayr",
        f"% manual reference verification dataset, version {pin.version}, doi:{pin.doi},",
        f"% licence {pin.licence_id}. Changed from the original CSV: each reference string is one",
        "% item keyed by document and reference number, LaTeX-escaped, URLs wrapped for LaTeX,",
        "% trailing whitespace removed. Labels are not part of this file. See NOTICE.",
        f"\\begin{{thebibliography}}{{{len(rows)}}}",
        "",
    ]
    for r in rows:
        lines.append(f"\\bibitem{{{r.key}}}")
        lines.append(escape_reference(r.reference.strip()))
        lines.append("")
    lines.append("\\end{thebibliography}")
    return ("\n".join(lines) + "\n").encode("utf-8")


# -- gold and baseline ----------------------------------------------------------------------------


def _attribution(pin: PinnedRecord) -> str:
    return (
        f"Badalova, F. and Mayr, P. {pin.title}. Zenodo, version {pin.version} "
        f"({pin.publication_date}), doi:{pin.doi}. Licensed under {pin.licence_id}."
    )


def gold_records(
    rows: Sequence[BmRow], pin: PinnedRecord, csv_sha256: str
) -> tuple[ExternalGoldReference, ...]:
    """One validated gold record per row, in row order (document, then reference number)."""
    pinned_csv = next(f for f in pin.files if f.name == pin.csv_file)
    out: list[ExternalGoldReference] = []
    for r in rows:
        out.append(
            ExternalGoldReference(
                case_id=f"X-{r.document_id}",
                key=r.key,
                logical_key="key:" + r.key.casefold(),
                suite="X",
                split="test",
                document_id=r.document_id,
                reference_number=r.reference_number,
                reference=r.reference,
                authors_label="verified" if r.label == "verified" else "problematic",
                gold_class="bm_verified" if r.label == "verified" else "bm_problematic",
                in_gen=r.label == "verified",
                unsafe_verdicts=("LIKELY_FABRICATED",) if r.label == "verified" else (),
                tool_flags=dict(r.flags),
                provenance=ExternalProvenance(
                    source_id=f"zenodo:{pin.record_id}",
                    doi=pin.doi,
                    version=pin.version,
                    licence_id=pin.licence_id,
                    attribution=_attribution(pin),
                    source_file=pinned_csv.name,
                    source_sha256=csv_sha256,
                    source_row=r.row,
                    converter=CONVERTER,
                    label_source="manual_label of the source CSV, unchanged",
                    adjudication="manual verification by the dataset authors; not re-adjudicated",
                ),
            )
        )
    return tuple(out)


def _round_half_even(numerator: int, denominator: int, places: int) -> str:
    """``numerator / denominator`` rounded half-to-even to ``places`` decimals, exactly."""
    scale = 10**places
    q, rem = divmod(numerator * scale, denominator)
    if rem * 2 > denominator or (rem * 2 == denominator and q % 2 == 1):
        q += 1
    whole, frac = divmod(q, scale)
    return f"{whole}.{frac:0{places}d}" if places else str(whole)


def rate(numerator: int, denominator: int) -> Rate:
    """An exact proportion with its 6-decimal value (``None`` for 0/0)."""
    value = None if denominator == 0 else _round_half_even(numerator, denominator, 6)
    return Rate(numerator=numerator, denominator=denominator, value=value)


def baseline(items: Iterable[tuple[bool, Mapping[str, bool]]]) -> tuple[BaselineRow, ...]:
    """Each tool's confusion counts; ``items`` are ``(problematic, {column: flagged})`` pairs.

    Positive = ``problematic``; a flag on a ``verified`` item is a false positive."""
    pairs = list(items)
    rows: list[BaselineRow] = []
    for tool, column in TOOLS:
        tp = sum(1 for p, f in pairs if p and f[column])
        fn = sum(1 for p, f in pairs if p and not f[column])
        fp = sum(1 for p, f in pairs if not p and f[column])
        tn = sum(1 for p, f in pairs if not p and not f[column])
        rows.append(
            BaselineRow(
                tool=tool,
                column=column,
                tp=tp,
                tn=tn,
                fp=fp,
                fn=fn,
                recall=rate(tp, tp + fn),
                fp_rate=rate(fp, fp + tn),
            )
        )
    return tuple(rows)


def _two_places(r: Rate) -> str | None:
    return None if r.denominator == 0 else _round_half_even(r.numerator, r.denominator, 2)


def baseline_differences(rows: Sequence[BaselineRow], pin: PinnedRecord) -> list[str]:
    """Differences between a computed baseline and the published table (2-decimal rates)."""
    problems: list[str] = []
    computed = {r.tool: r for r in rows}
    for expected in pin.baseline:
        got = computed.get(expected.tool)
        if got is None:
            problems.append(f"baseline has no row for {expected.tool}")
            continue
        found = (got.tp, got.tn, got.fp, got.fn, _two_places(got.recall), _two_places(got.fp_rate))
        want = (expected.tp, expected.tn, expected.fp, expected.fn, expected.recall, expected.fp_rate)
        if found != want:
            problems.append(
                f"baseline of {expected.tool} is (TP, TN, FP, FN, recall, FP rate) = {found}, expected {want}"
            )
    extra = sorted(set(computed) - {b.tool for b in pin.baseline})
    if extra:
        problems.append(f"baseline has unexpected tools {extra}")
    return problems


def baseline_markdown(rows: Sequence[BaselineRow]) -> str:
    """The baseline in the layout of EVALUATION.md section 2.13 (rates to 2 decimals)."""
    out = [
        "| Tool | TP | TN | FP | FN | Recall | FP rate on verified |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        out.append(
            f"| {r.tool} | {r.tp} | {r.tn} | {r.fp} | {r.fn} | "
            f"{_two_places(r.recall) or 'n/a'} | {_two_places(r.fp_rate) or 'n/a'} |"
        )
    return "\n".join(out) + "\n"


def title_confidence(report: Mapping[str, Any], keys: Sequence[str]) -> Rate:
    """The share of ``keys`` whose record in a CiteProof JSON report (``report.json``) has a
    title extracted at HIGH confidence. A key without a record, or a record without a title,
    counts as not HIGH; the denominator is ``len(keys)``."""
    result = report.get("result")
    records = result.get("records") if isinstance(result, Mapping) else None
    high: set[str] = set()
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, Mapping):
            continue
        fields = record.get("fields")
        title = fields.get("title") if isinstance(fields, Mapping) else None
        uncertainty = title.get("uncertainty") if isinstance(title, Mapping) else None
        if isinstance(uncertainty, Mapping) and uncertainty.get("confidence") == "high":
            high.add(str(record.get("key")))
    wanted = set(keys)
    return rate(len(high & wanted), len(wanted))


# -- serialisation --------------------------------------------------------------------------------


def _json(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _gold_jsonl(records: Sequence[ExternalGoldReference]) -> bytes:
    return "".join(_json(r.model_dump(mode="json")) + "\n" for r in records).encode("utf-8")


def load_gold(data: bytes) -> tuple[ExternalGoldReference, ...]:
    """Validated gold records of a gold JSONL file (one JSON object per line)."""
    return tuple(
        ExternalGoldReference.model_validate_json(line) for line in data.decode("utf-8").splitlines() if line
    )


def _notice(pin: PinnedRecord) -> bytes:
    text = f"""Suite X of the CiteProof benchmark

The files in this folder are derived from:

  Badalova, F. and Mayr, P. {pin.title}.
  Zenodo, version {pin.version} ({pin.publication_date}). doi:{pin.doi}
  https://doi.org/{pin.doi}

The source is licensed under the Creative Commons Attribution 4.0 International licence
({pin.licence_id}, https://creativecommons.org/licenses/by/4.0/). The derived files are
distributed under the same licence.

Changes made to the source:

- The reference strings of {pin.csv_file} were split by document into one
  thebibliography .bbl file per document (P1.bbl, P2.bbl, P3.bbl), written by the converter
  named in MANIFEST.json (no file is edited by hand). Each item
  is keyed by document and reference number (P1_R1, ...). Each string was LaTeX-escaped and
  its URLs were wrapped in \\url{{}}; the byte-order mark and trailing whitespace were
  removed. Characters damaged by an encoding conversion in the source were kept as they are.
- The manual labels and the six tools' outputs were written, unchanged, to
  {GOLD_FILE} with the benchmark's gold fields.
- {BASELINE_FILE} holds each tool's confusion counts computed from those labels and outputs.
- The source README.md and CSV are not redistributed here; citeproof-bench fetch
  badalova-mayr downloads them from Zenodo and checks their SHA-256 values.
"""
    return text.encode("utf-8")


@dataclass(frozen=True, slots=True)
class Conversion:
    """The converted files (name to bytes), the rows, the gold records and the baseline."""

    files: dict[str, bytes]
    rows: tuple[BmRow, ...]
    gold: tuple[ExternalGoldReference, ...]
    baseline: tuple[BaselineRow, ...]


def _documents(rows: Sequence[BmRow]) -> list[dict[str, object]]:
    docs: list[dict[str, object]] = []
    for doc in sorted({r.document_id for r in rows}, key=lambda d: int(d[1:])):
        mine = [r for r in rows if r.document_id == doc]
        first = mine[0]
        docs.append(
            {
                "document_id": doc,
                "title": first.document_title,
                "url": first.document_url,
                "venue": first.document_venue,
                "year": first.document_year,
                "bbl": bbl_name(doc),
                "case_id": f"X-{doc}",
                "references": len(mine),
                "verified": sum(not r.problematic for r in mine),
                "problematic": sum(r.problematic for r in mine),
            }
        )
    return docs


def convert(source: Mapping[str, bytes], pin: PinnedRecord) -> Conversion:
    """Convert the pinned source files (file name to bytes) into the suite ``X`` files.

    Raises :class:`IntegrityError` listing every difference when a file is missing or differs
    from its pin, when the CSV breaks an invariant, when the label counts differ, or when the
    computed baseline differs from the published table."""
    problems: list[str] = []
    for pinned in pin.files:
        data = source.get(pinned.name)
        if data is None:
            problems.append(f"{pinned.name} is missing")
        else:
            problems.extend(check_file(pinned.name, data, pin))
    if pin.licence_id not in LICENCE_ALLOW_LIST:
        problems.append(f"licence id {pin.licence_id!r} is not on the allow-list")
    if problems:
        raise IntegrityError(problems)
    csv_bytes = source[pin.csv_file]
    rows = parse_csv(csv_bytes)
    problems = check_counts(rows, pin)
    computed = baseline((r.problematic, dict(r.flags)) for r in rows)
    problems.extend(baseline_differences(computed, pin))
    if problems:
        raise IntegrityError(problems)
    csv_sha = sha256_hex(csv_bytes)
    gold = gold_records(rows, pin, csv_sha)
    files: dict[str, bytes] = {}
    for doc in (d.document_id for d in pin.documents):
        files[bbl_name(doc)] = _bbl(doc, [r for r in rows if r.document_id == doc], pin)
    files[GOLD_FILE] = _gold_jsonl(gold)
    files[BASELINE_FILE] = (
        _json(
            {
                "source": {"doi": pin.doi, "version": pin.version, "file": pin.csv_file, "sha256": csv_sha},
                "positive_class": "problematic",
                "verified": sum(not r.problematic for r in rows),
                "problematic": sum(r.problematic for r in rows),
                "tools": [r.model_dump(mode="json") for r in computed],
            }
        )
        + "\n"
    ).encode("utf-8")
    files[NOTICE_FILE] = _notice(pin)
    manifest = {
        "converter": CONVERTER,
        "source": {
            "record_id": pin.record_id,
            "doi": pin.doi,
            "version": pin.version,
            "publication_date": pin.publication_date,
            "licence_id": pin.licence_id,
            "title": pin.title,
            "files": [{"name": f.name, "size": f.size, "sha256": f.sha256} for f in pin.files],
        },
        "documents": _documents(rows),
        "outputs": [
            {"name": name, "size": len(data), "sha256": sha256_hex(data)}
            for name, data in sorted(files.items())
        ],
        "suite": "X",
        "split": "test",
    }
    files[MANIFEST_FILE] = (_json(manifest) + "\n").encode("utf-8")
    return Conversion(files=dict(sorted(files.items())), rows=rows, gold=gold, baseline=computed)
