"""Stage 'parse': Parse/extract every artifact into a Document: BibFile + raw records (.bib), .bbl
items, citations (.tex/.aux/.bcf), PDF references and citations (RawPdf from adapters.pdf).

Per input format:

* ``.bib`` (BibTeX, biblatex): :func:`citeproof.formats.bibtex.reader.read_bib` (lossless,
  never raising on malformed content); one :class:`~citeproof.model.bibfile.BibFile` each.
* ``.bbl``: :func:`citeproof.formats.bbl.thebibliography.read_bbl` (bibtex ``thebibliography``
  or biber data files); one record per item.
* ``.tex``: :func:`citeproof.formats.latex.scanner.scan_tex`: citation commands, the
  manuscript authors, ``\\bibliographystyle`` and a hand-written ``thebibliography`` (records
  of source format ``latex_thebibliography``, read with the ``.bbl`` item grammar).
* ``.aux``: :func:`citeproof.formats.latex.auxfile.read_aux_tree` from every main ``.aux`` (one
  that no other ``.aux`` input ``\\@input``\\ s), so included files are read in context.
* ``.bcf``: :func:`citeproof.formats.latex.bcf.read_bcf`.
* PDF: :func:`citeproof.adapters.pdf.plumber.read_pdf` then the rule-based extraction
  :func:`citeproof.extract.pdf.selfcheck.extract_pdf` with the pinned de-hyphenation word list.
  Every extracted entry becomes a record of source format ``pdf_reference`` (no citation key;
  the printed label as ``label``; the hyperref destination ``cite.<key>``, when the entry has
  one, as its logical location, which alignment uses). ``pdf.use_hyperref_anchors = false``
  ignores ``cite.*`` destinations and links. ``pdf.max_entry_chars`` is the overlong limit.
* Plain-text reference lists (``reflist``: pasted text, ``.txt``, ``.docx``, ``.odt``):
  :func:`citeproof.formats.reflist.read_reference_list` on the text (a Word/OpenDocument file is
  opened by :func:`citeproof.adapters.fs.office.read_office_parts`, its paragraphs read by
  :func:`citeproof.formats.reflist.docx.office_text`, and its italic spans passed on); one
  ``text_reference`` record per reference with its read tier
  (:func:`citeproof.formats.reflist.records.text_records`). The ``[input]`` limits refuse a
  longer list (:class:`~citeproof.errors.InputError`). A document that cannot be opened, an
  empty list, uncertain reference boundaries and text that was not read are reported as
  ``reflist.*`` diagnostics; the last two are also published as the stage findings
  ``extract.segmentation_uncertain`` and ``extract.content_ignored`` (:func:`reflist_findings`).
* Style inputs (``.bst``, ``.csl``) are not parsed here; the render stage reads them.

**Citations.** The occurrences come from ONE kind of manuscript source so a citation is never
counted twice: ``.tex`` if any is given, else the PDF, else ``.aux``, else ``.bcf``. Every
cited key resolves to the first record with that key in each artifact (exact key, else the
case-folded key when unique); ``\\nocite{*}`` (key ``*``) resolves to every ``.bib`` entry. A
PDF citation resolves to the extracted entries it names; its ``keys`` keep only hyperref keys
whose target is not in the extracted list (they are then resolved like LaTeX keys). The align
stage adds the records linked to the resolved ones.

**Document facts.** ``detected_style`` is the ``\\bibliographystyle`` of the ``.tex`` (else the
``\\bibstyle`` of the ``.aux``) as a ``.bst`` name, resolved later by the render stage;
``page_count`` is the page count of the PDF when exactly one is given; the manuscript authors
are ``manuscript.authors`` from the configuration (provenance ``user``), else the ``\\author``
of the first ``.tex`` that has one.
"""

from __future__ import annotations

import functools
import posixpath
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

from citeproof.adapters.data import read_bytes
from citeproof.adapters.fs.office import OfficeReadError, read_office_parts
from citeproof.adapters.pdf.plumber import read_pdf
from citeproof.config.models import InputConfig, PdfConfig
from citeproof.core.diagnostics import diagnostic
from citeproof.core.normalize.names import parse_name
from citeproof.core.refparse.reasons import checked_reasons
from citeproof.errors import InputError, UnsupportedFormatError
from citeproof.extract.pdf.joiner import DEFAULT_WORDLIST, WordList
from citeproof.extract.pdf.raw import RawPdf
from citeproof.extract.pdf.selfcheck import EXTRACT_DEFAULTS, ExtractedEntry, PdfExtraction, extract_pdf
from citeproof.formats.bbl.macros import BblSource
from citeproof.formats.bbl.thebibliography import bibitem_records, parse_thebibliography, read_bbl
from citeproof.formats.bibtex.reader import read_bib
from citeproof.formats.detect import detect_format
from citeproof.formats.latex.auxfile import AuxFile, read_aux, read_aux_tree
from citeproof.formats.latex.bcf import BcfFile, read_bcf
from citeproof.formats.latex.scanner import TexScan, scan_tex
from citeproof.formats.reflist import ReflistLimits, ReflistReading, read_reference_list
from citeproof.formats.reflist.canonical import canonical_text
from citeproof.formats.reflist.docx import OfficeLimitError, OfficeTextError, office_text
from citeproof.formats.reflist.records import text_records
from citeproof.model.base import check_deterministic_text
from citeproof.model.bibfile import BibFile
from citeproof.model.citation import CitationOccurrence, occurrence_sort_key
from citeproof.model.document import Document, InputArtifact, StyleRef
from citeproof.model.enums import (
    Confidence,
    InputFormat,
    InputRole,
    ProvenanceKind,
    RecordSourceFormat,
    StyleKind,
)
from citeproof.model.fields import Diagnostic, FieldValue, Provenance, Uncertainty
from citeproof.model.location import SourceLocation
from citeproof.model.person import Person
from citeproof.model.record import BibRecord
from citeproof.model.rules_context import SubFinding
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.stages.ingest import artifact_text

__all__ = [
    "CITATION_SOURCES",
    "PARSED_FORMATS",
    "ParseIn",
    "ParseOut",
    "pdf_records",
    "reflist_findings",
    "reflist_style_args",
    "resolve_keys",
    "run",
]

#: Formats this stage turns into document content (style files are read by the render stage).
PARSED_FORMATS: tuple[InputFormat, ...] = (
    InputFormat.BIBTEX,
    InputFormat.BIBLATEX,
    InputFormat.BBL,
    InputFormat.LATEX,
    InputFormat.AUX,
    InputFormat.BCF,
    InputFormat.PDF,
    InputFormat.REFLIST,
)

#: Manuscript sources of citation occurrences, most direct first (only the first present is used).
CITATION_SOURCES: tuple[InputFormat, ...] = (
    InputFormat.LATEX,
    InputFormat.PDF,
    InputFormat.AUX,
    InputFormat.BCF,
)

_SOURCE_FORMATS = frozenset({RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY})
_NOCITE_ALL = "*"
_ANCHOR_PREFIX = "cite."
_OFFICE_VARIANTS: dict[str | None, Literal["docx", "odt"]] = {"docx": "docx", "odt": "odt"}
_DROPPED_WHAT = {
    "reference_heading_stripped": "a heading",
    "leading_text_dropped": "text before the list",
    "web_link_label_removed": "a web link label",
    "invisible_control_characters": "control characters",
}
#: Paragraphs a document may have per reference it may hold (headings, blank paragraphs,
#: references split over several paragraphs).
_MAX_PARAGRAPHS_PER_REFERENCE = 20
#: Stage-finding code published for a ``reflist.*`` diagnostic.
_REFLIST_FINDINGS = {
    "reflist.segmentation_uncertain": "extract.segmentation_uncertain",
    "reflist.content_ignored": "extract.content_ignored",
}


@dataclass(frozen=True, slots=True)
class ParseIn:
    artifacts: tuple[InputArtifact, ...]
    contents: dict[str, bytes]


@dataclass(frozen=True, slots=True)
class ParseOut:
    document: Document
    pdf_extractions: Mapping[str, PdfExtraction] = field(default_factory=dict)  # artifact_id -> extraction


# -- helpers -----------------------------------------------------------------------------------


def _diag_key(d: Diagnostic) -> bytes:
    return d.stable_json()


def _located(d: Diagnostic, art: InputArtifact) -> Diagnostic:
    """``d`` with the artifact as its location when it has none (diagnostics of two inputs
    with the same text stay apart)."""
    if d.location is None:
        return d.model_copy(update={"location": SourceLocation(artifact_id=art.artifact_id, path=art.path)})
    if d.location.artifact_id is None:
        loc = d.location.model_copy(
            update={"artifact_id": art.artifact_id, "path": d.location.path or art.path}
        )
        return d.model_copy(update={"location": loc})
    return d


@functools.cache
def _wordlist() -> WordList:
    """The pinned de-hyphenation word list (packaged data, loaded once per process)."""
    return WordList.from_bytes(read_bytes(DEFAULT_WORDLIST), DEFAULT_WORDLIST)


def _without_anchors(raw: RawPdf) -> RawPdf:
    """``raw`` without hyperref ``cite.*`` destinations and links (``use_hyperref_anchors = false``).

    Only elements are removed, so the sorted-order invariants of the model still hold."""
    pages = tuple(
        p.model_copy(
            update={
                "links": tuple(
                    a for a in p.links if a.dest_name is None or not a.dest_name.startswith(_ANCHOR_PREFIX)
                )
            }
        )
        for p in raw.pages
    )
    destinations = tuple(d for d in raw.destinations if not d.is_cite)
    return raw.model_copy(update={"pages": pages, "destinations": destinations})


def _printed_label(entry: ExtractedEntry, style_family: str | None) -> str | None:
    """The label printed in front of the entry (``[3]``, ``3.``, ``[Knu84]``), or None."""
    value = entry.value("label")
    if entry.number is not None:
        return f"{entry.number}." if style_family == "numeric-dot" else f"[{entry.number}]"
    if value:
        return f"[{value}]"
    return None


def pdf_records(extraction: PdfExtraction, art: InputArtifact) -> tuple[BibRecord, ...]:
    """One ``pdf_reference`` record per extracted entry (ordinal = entry ordinal - 1)."""
    out: list[BibRecord] = []
    prefix = art.artifact_id[:16]
    for entry in extraction.entries:
        ordinal = entry.ordinal - 1
        label = _printed_label(entry, extraction.style_family)
        location = SourceLocation(
            artifact_id=art.artifact_id,
            path=art.path,
            pdf_page=entry.page,
            page_label=entry.page_label,
            regions=entry.regions,
            logical=f"{_ANCHOR_PREFIX}{entry.key}" if entry.key else None,
        )
        fields: dict[str, FieldValue] = {}
        for fv in entry.fields:
            if fv.name == "label" or fv.name in fields:
                continue
            fields[fv.name] = fv.model_copy(
                update={"provenance": fv.provenance.model_copy(update={"location": location})}
            )
        u = entry.uncertainty
        type_conf = u.confidence if u.confidence.rank < Confidence.HIGH.rank else Confidence.HIGH
        if entry.entry_type is None:
            type_unc = Uncertainty(
                confidence=Confidence.UNKNOWN, reasons=checked_reasons(("field_from_fallback_rule",))
            )
        else:
            type_unc = Uncertainty(
                confidence=type_conf, reasons=u.reasons if type_conf.rank < Confidence.HIGH.rank else ()
            )
        entry_type = entry.entry_type or "misc"
        out.append(
            BibRecord(
                record_id=f"{prefix}:{ordinal}",
                artifact_id=art.artifact_id,
                ordinal=ordinal,
                source_format=RecordSourceFormat.PDF_REFERENCE,
                key=None,
                label=label,
                entry_type=entry_type,
                original_entry_type=entry_type,
                fields={name: fields[name] for name in sorted(fields)},
                view_uncertainty={"entry_type": type_unc},
                raw_text=entry.raw_text,
                location=location,
                uncertainty=u,
            )
        )
    return tuple(out)


def _pdf_occurrences(
    extraction: PdfExtraction, art: InputArtifact, records: Sequence[BibRecord]
) -> tuple[CitationOccurrence, ...]:
    ids = {r.ordinal + 1: r.record_id for r in records}
    out: list[CitationOccurrence] = []
    for c in extraction.citations:
        occ = c.to_occurrence(art.artifact_id, ids, art.path)
        unresolved = tuple(t.key for t in c.targets if t.key is not None and not t.entries)
        if unresolved != occ.keys:
            occ = occ.model_copy(update={"keys": unresolved})
        out.append(occ)
    return tuple(out)


def resolve_keys(
    citations: Iterable[CitationOccurrence], records: Sequence[BibRecord]
) -> tuple[CitationOccurrence, ...]:
    """Add to every citation the records its keys name (module docstring)."""
    by_artifact: dict[str, list[BibRecord]] = {}
    for r in records:
        if r.key is not None:
            by_artifact.setdefault(r.artifact_id, []).append(r)
    exact: dict[str, list[str]] = {}
    folded: dict[str, list[str]] = {}
    for aid in sorted(by_artifact):
        first: dict[str, BibRecord] = {}
        for r in sorted(by_artifact[aid], key=lambda r: r.ordinal):
            assert r.key is not None
            first.setdefault(r.key, r)
        fold_groups: dict[str, list[BibRecord]] = {}
        for key, r in first.items():
            exact.setdefault(key, []).append(r.record_id)
            fold_groups.setdefault(key.casefold(), []).append(r)
        for fk, group in fold_groups.items():
            if len(group) == 1:
                folded.setdefault(fk, []).append(group[0].record_id)
    every_source = [r.record_id for r in records if r.source_format in _SOURCE_FORMATS]
    out: list[CitationOccurrence] = []
    for occ in citations:
        resolved = list(occ.resolved_record_ids)
        for key in occ.keys:
            hits = every_source if key == _NOCITE_ALL else exact.get(key) or folded.get(key.casefold(), [])
            for rid in hits:
                if rid not in resolved:
                    resolved.append(rid)
        if tuple(resolved) != occ.resolved_record_ids:
            occ = occ.model_copy(update={"resolved_record_ids": tuple(resolved)})
        out.append(occ)
    return tuple(out)


def _aux_mains(auxes: Sequence[tuple[InputArtifact, AuxFile]]) -> list[InputArtifact]:
    """``.aux`` inputs that no other ``.aux`` input includes (an ``\\@input`` target is taken
    relative to the directory of the file that names it)."""
    included: set[str] = set()
    for art, aux in auxes:
        base = posixpath.dirname(art.path)
        for target, _pos in aux.inputs:
            included.add(
                posixpath.normpath(posixpath.join(base, target)) if base else posixpath.normpath(target)
            )
    return [art for art, _ in auxes if art.path not in included]


def _manuscript_authors(
    config_authors: Sequence[str], scans: Sequence[TexScan]
) -> tuple[tuple[Person, ...], Provenance | None]:
    if config_authors:
        persons: list[Person] = []
        for name in config_authors:
            person, _reasons = parse_name(name)
            if person is not None:
                persons.append(person)
        if persons:
            return tuple(persons), Provenance(kind=ProvenanceKind.USER)
    for scan in scans:
        prov = scan.author_provenance()
        if scan.authors and prov is not None:
            return scan.authors, prov
    return (), None


# -- the stage ------------------------------------------------------------------------------------


@dataclass
class _Collected:
    records: list[BibRecord] = field(default_factory=list)
    bib_files: list[BibFile] = field(default_factory=list)
    diagnostics: dict[bytes, Diagnostic] = field(default_factory=dict)
    citations: dict[InputFormat, list[CitationOccurrence]] = field(default_factory=dict)
    scans: list[TexScan] = field(default_factory=list)
    auxes: list[tuple[InputArtifact, AuxFile]] = field(default_factory=list)
    bcfs: list[BcfFile] = field(default_factory=list)
    extractions: dict[str, PdfExtraction] = field(default_factory=dict)

    def diag(self, d: Diagnostic, art: InputArtifact) -> None:
        d = _located(d, art)
        self.diagnostics.setdefault(_diag_key(d), d)

    def cite(self, fmt: InputFormat, occs: Iterable[CitationOccurrence]) -> None:
        self.citations.setdefault(fmt, []).extend(occs)


def _parse_bib(c: _Collected, art: InputArtifact, data: bytes) -> None:
    dialect: Literal["bibtex", "biblatex"] = "biblatex" if art.format is InputFormat.BIBLATEX else "bibtex"
    result = read_bib(data, artifact_id=art.artifact_id, path=art.path, dialect=dialect)
    c.bib_files.append(result.bib_file)
    c.records.extend(result.records)
    for d in result.diagnostics:
        c.diag(d, art)


def _parse_bbl(c: _Collected, art: InputArtifact, data: bytes) -> None:
    result = read_bbl(data, artifact_id=art.artifact_id, path=art.path)
    c.records.extend(result.records)
    for d in result.diagnostics:
        c.diag(d, art)


def _parse_tex(c: _Collected, art: InputArtifact, data: bytes) -> None:
    scan = scan_tex(data, artifact_id=art.artifact_id, path=art.path)
    c.scans.append(scan)
    c.cite(InputFormat.LATEX, scan.occurrences())
    for d in scan.diagnostics:
        c.diag(d, art)
    if scan.bibitems:
        source = BblSource(data, artifact_id=art.artifact_id, path=art.path)
        parsed = parse_thebibliography(source.text)
        c.records.extend(
            bibitem_records(
                parsed.items,
                artifact_id=art.artifact_id,
                source=source,
                path=art.path,
                source_format=RecordSourceFormat.LATEX_THEBIBLIOGRAPHY,
            )
        )


def _parse_pdf(c: _Collected, art: InputArtifact, data: bytes, pdf_cfg: PdfConfig) -> None:
    raw = read_pdf(data)
    if not pdf_cfg.use_hyperref_anchors:
        raw = _without_anchors(raw)
    cfg = replace(EXTRACT_DEFAULTS, max_entry_chars=pdf_cfg.max_entry_chars)
    extraction = extract_pdf(raw, _wordlist(), cfg)
    c.extractions[art.artifact_id] = extraction
    records = pdf_records(extraction, art)
    c.records.extend(records)
    c.cite(InputFormat.PDF, _pdf_occurrences(extraction, art, records))
    for d in extraction.diagnostics:
        c.diag(d, art)


def _lines(first: int, last: int) -> str:
    return f"line {first}" if first == last else f"lines {first}-{last}"


def _quoted(text: str) -> str:
    """`` "text"`` when it can be stored in a diagnostic, else nothing."""
    try:
        check_deterministic_text(text)
    except ValueError:
        return ""
    return f' "{text}"'


def _reflist_diagnostics(c: _Collected, art: InputArtifact, reading: ReflistReading) -> None:
    def at(first: int | None = None, last: int | None = None) -> SourceLocation:
        return SourceLocation(artifact_id=art.artifact_id, path=art.path, line=first, end_line=last)

    for d in reading.dropped:
        what = _DROPPED_WHAT.get(d.reason, "text")
        c.diag(
            diagnostic(
                "reflist.content_ignored",
                {"detail": f"{what} at {_lines(d.line, d.end_line)}{_quoted(d.text)}"},
                at(d.line, d.end_line),
            ),
            art,
        )
    if not reading.entries:
        c.diag(diagnostic("reflist.no_references", {}, at()), art)
        return
    if reading.style is not None:
        c.diag(diagnostic("reflist.style", reflist_style_args(reading), at()), art)
    total = len(reading.entries)
    if reading.strategy == "segmentation_failed":
        detail = (
            f"no numbering, blank lines or one-reference-per-line layout was found; the {total} "
            "parts were not checked"
        )
    else:
        uncertain = [
            e
            for e in reading.entries
            if e.boundary.rank < Confidence.HIGH.rank or "entry_boundary_uncertain" in e.reasons
        ]
        if not uncertain:
            return
        detail = f"{len(uncertain)} of {total} references have uncertain boundaries"
    c.diag(diagnostic("reflist.segmentation_uncertain", {"detail": detail}, at()), art)


def reflist_style_args(reading: ReflistReading) -> dict[str, str]:
    """The arguments of the ``reflist.style`` diagnostic: the grammar style the list was read
    in, how it was chosen (``detected`` or ``read as``) and the detection confidence (``high``,
    ``medium``, ``low``; ``chosen`` when the style was given)."""
    style = reading.style or "unknown"
    if reading.style_source == "read_as":
        return {"style": style, "source": "read as", "confidence": "chosen"}
    det = reading.detection
    weak = det is None or "style_undetected" in det.reasons
    level = "low" if weak or det is None else det.confidence.value
    confidence = {"exact": "high", "high": "high", "medium": "medium"}.get(level, "low")
    return {"style": style, "source": "detected", "confidence": confidence}


def _parse_reflist(c: _Collected, art: InputArtifact, data: bytes, cfg: InputConfig) -> None:
    kind = _OFFICE_VARIANTS.get(_office_kind(art, data))
    paragraphs = kind is not None
    utf8_text: str | None = None
    emphasis: tuple[tuple[int, int], ...] = ()
    if kind is not None:
        try:
            parts = read_office_parts(data, kind, art.path)
            office = office_text(
                parts.main,
                kind,
                parts.numbering,
                max_chars=cfg.max_reflist_chars,
                max_paragraphs=_MAX_PARAGRAPHS_PER_REFERENCE * cfg.max_reflist_references,
            )
        except OfficeReadError as exc:
            c.diag(diagnostic("reflist.document_unreadable", {"reason": exc.reason}), art)
            return
        except OfficeLimitError as exc:
            raise InputError(f"{art.path}: {exc}") from None
        except OfficeTextError as exc:
            c.diag(diagnostic("reflist.document_unreadable", {"reason": str(exc)}), art)
            return
        text = office.text
        emphasis = office.emphasis
        for count, one, many in (
            (office.deleted_runs, "tracked deletion", "tracked deletions"),
            (office.field_codes, "field code", "field codes"),
        ):
            what = one if count == 1 else many
            if count:
                c.diag(
                    diagnostic("reflist.content_ignored", {"detail": f"{count} {what} of the document"}), art
                )
    else:
        text = artifact_text(data, art.encoding)
        canon = canonical_text(text)
        if canon.encode("utf-8", errors="surrogateescape") == data:
            utf8_text = canon
    limits = ReflistLimits(max_references=cfg.max_reflist_references, max_chars=cfg.max_reflist_chars)
    reading = read_reference_list(
        text,
        words=_wordlist(),
        style=cfg.reflist_style,
        limits=limits,
        paragraphs=paragraphs,
        emphasis=emphasis,
    )
    if reading.limit_exceeded is not None:
        raise InputError(f"{art.path}: {reading.limit_exceeded}")
    c.records.extend(text_records(reading, art.artifact_id, art.path, utf8_text=utf8_text))
    _reflist_diagnostics(c, art, reading)


def _office_kind(art: InputArtifact, data: bytes) -> str | None:
    """``docx`` / ``odt`` for a Word or OpenDocument input (its detection variant), else None."""
    if art.encoding is not None:
        return None
    return detect_format(data, art.path).variant


def reflist_findings(document: Document) -> dict[str, tuple[SubFinding, ...]]:
    """The stage findings of the ``reflist.*`` diagnostics of ``document`` (module docstring);
    the discriminator names the artifact and the lines."""
    out: dict[str, list[SubFinding]] = {}
    for d in document.diagnostics:
        code = _REFLIST_FINDINGS.get(d.code)
        if code is None:
            continue
        loc = d.location
        where = (loc.artifact_id or "")[:16] if loc is not None else ""
        if loc is not None and loc.line is not None:
            where += f":{loc.line}"
        elif "detail" in d.args:
            where += f":{d.args['detail']}"
        out.setdefault(code, []).append(
            SubFinding(discriminator=where, message_args=dict(d.args), location=loc)
        )
    return {code: tuple(sorted(items, key=lambda s: s.discriminator)) for code, items in sorted(out.items())}


def _finish_aux(c: _Collected, contents: Mapping[str, bytes]) -> None:
    if not c.auxes:
        return
    files = {art.path: contents[art.artifact_id] for art, _ in c.auxes}
    ids = {art.path: art.artifact_id for art, _ in c.auxes}
    by_path = {art.path: art for art, _ in c.auxes}
    for main in _aux_mains(c.auxes):
        tree = read_aux_tree(main.path, files, artifact_ids=ids)
        for d in tree.diagnostics:
            c.diag(d, main)
        for f in tree.files:
            if f.path is None:
                continue
            for d in f.diagnostics:
                c.diag(d, by_path[f.path])
    for _art, aux in c.auxes:
        c.cite(InputFormat.AUX, aux.occurrences())


def _detected_style(c: _Collected) -> StyleRef | None:
    for scan in c.scans:
        if scan.bibliography_style:
            return StyleRef(kind=StyleKind.BST, name=scan.bibliography_style, source="kpsewhich")
    for _art, aux in c.auxes:
        if aux.bibstyle:
            return StyleRef(kind=StyleKind.BST, name=aux.bibstyle, source="kpsewhich")
    return None


def run(ctx: RunContext, inp: ParseIn) -> ParseOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    artifacts = tuple(sorted(inp.artifacts, key=lambda a: a.artifact_id))
    c = _Collected()
    for art in artifacts:
        if art.role is InputRole.STYLE:
            continue
        data = inp.contents[art.artifact_id]
        if art.format in (InputFormat.BIBTEX, InputFormat.BIBLATEX):
            _parse_bib(c, art, data)
        elif art.format is InputFormat.BBL:
            _parse_bbl(c, art, data)
        elif art.format is InputFormat.LATEX:
            _parse_tex(c, art, data)
        elif art.format is InputFormat.AUX:
            c.auxes.append((art, read_aux(data, artifact_id=art.artifact_id, path=art.path)))
        elif art.format is InputFormat.BCF:
            bcf = read_bcf(data, artifact_id=art.artifact_id, path=art.path)
            c.bcfs.append(bcf)
            c.cite(InputFormat.BCF, bcf.occurrences())
            for d in bcf.diagnostics:
                c.diag(d, art)
        elif art.format is InputFormat.PDF:
            _parse_pdf(c, art, data, ctx.config.pdf)
        elif art.format is InputFormat.REFLIST:
            _parse_reflist(c, art, data, ctx.config.input)
        else:
            raise UnsupportedFormatError(
                f"{art.path}: {art.format.value} inputs are not parsed by this stage"
            )
    _finish_aux(c, inp.contents)

    records = sorted(c.records, key=lambda r: (r.artifact_id, r.ordinal))
    citations: tuple[CitationOccurrence, ...] = ()
    for fmt in CITATION_SOURCES:
        if c.citations.get(fmt):
            citations = resolve_keys(c.citations[fmt], records)
            break
    citations = tuple(sorted(citations, key=lambda o: occurrence_sort_key(o.occurrence_id)))
    authors, provenance = _manuscript_authors(ctx.config.manuscript.authors, c.scans)
    page_count = next(iter(c.extractions.values())).page_count if len(c.extractions) == 1 else None
    document = Document(
        artifacts=artifacts,
        records=tuple(records),
        citations=citations,
        detected_style=_detected_style(c),
        page_count=page_count,
        bib_files=tuple(sorted(c.bib_files, key=lambda b: b.artifact_id)),
        manuscript_authors=authors,
        manuscript_authors_provenance=provenance,
        diagnostics=tuple(c.diagnostics[k] for k in sorted(c.diagnostics)),
    )
    return ParseOut(document=document, pdf_extractions=dict(sorted(c.extractions.items())))
