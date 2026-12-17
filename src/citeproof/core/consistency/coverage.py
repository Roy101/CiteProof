"""Manuscript coverage: cited-but-missing references, listed-but-uncited entries, citations of
printed labels that no reference carries, and manuscripts in which no citation was detected.

Facts produced here (RULE_SPECIFICATION.md sections 4 and 4.1):

* **Unresolved keys** of a citation (``CitationFacts.unresolved_keys``, rule CP-COV-001): a
  key written in a ``\\cite``-family command, ``.aux`` or ``.bcf`` that names no entry of the
  bibliography. Keys are compared exactly, else case-insensitively (bibtex treats keys
  case-insensitively). The ``\\nocite{*}`` wildcard is never a key. A key is only judged when
  the run has a keyed bibliography (``.bib``, ``.bbl`` or a hand-written
  ``thebibliography``); a manuscript given alone yields no coverage facts. For PDF citations
  the printed labels are judged against the reference list of the same PDF
  (:func:`pdf_label_status`): a numeric label beyond the printed numbering of a list numbered
  1..N, an alphabetic label that no reference carries, and an
  author-year label that matches no reference, are unresolved. An author-year label whose
  author matches exactly one reference of another year is an attribution mismatch
  (:mod:`citeproof.core.consistency.attribution`), not a missing reference.
* **Cited but missing** (``DocumentFacts.cited_but_missing``): the sorted, unique unresolved
  keys and labels of the whole manuscript.
* **Uncited** (``DocumentFacts.uncited``): display keys of the records that no citation
  resolves to (after alignment, a citation of a ``.bib`` entry also resolves to its ``.bbl``
  item and printed reference). Empty when the manuscript has no citations, because then the
  coverage rules are not applicable (``entry.cited`` is null).
* **No citations** (stage finding ``coverage.no_citations``, rule CP-COV-003): a manuscript
  (``.tex`` or PDF) or a compiled ``.aux``/``.bcf`` was given, but no citation was found in it.

Shared helpers for the other consistency modules: :func:`display_key`,
:func:`primary_records` (the population of bibliography-wide consistency checks) and
:func:`printed_lists`.

Every function here is pure; collections are returned in a stable, explicit order.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.consistency.alignment import KEYED_RENDERINGS, SOURCES, label_key
from citeproof.core.normalize.names import fold_name, name_keys
from citeproof.model.citation import CitationOccurrence, occurrence_sort_key
from citeproof.model.document import Document
from citeproof.model.duplicates import DuplicateGroup
from citeproof.model.enums import CitationVia, DuplicateClass, InputFormat, InputRole, RecordSourceFormat
from citeproof.model.location import SourceLocation
from citeproof.model.person import Person
from citeproof.model.record import BibRecord, record_sort_key
from citeproof.model.rules_context import SubFinding

__all__ = [
    "NO_CITATIONS",
    "PDF_VIAS",
    "WILDCARD",
    "AuthorYearLabel",
    "Coverage",
    "LabelMatch",
    "LabelStatus",
    "analyze_coverage",
    "display_key",
    "family_matches",
    "first_person",
    "known_keys",
    "match_author_year_label",
    "no_citation_findings",
    "numeric_label",
    "parse_author_year_label",
    "pdf_label_status",
    "primary_records",
    "printed_lists",
    "unresolved_keys",
]

#: Stage-finding code of CP-COV-003.
NO_CITATIONS: Final = "coverage.no_citations"
#: The ``\\nocite{*}`` wildcard key.
WILDCARD: Final = "*"
#: Citation sources whose labels are printed text of a PDF.
PDF_VIAS: Final[frozenset[CitationVia]] = frozenset({CitationVia.PDF_TEXT, CitationVia.HYPERREF_LINK})

_MANUSCRIPT_FORMATS: Final = (InputFormat.LATEX, InputFormat.PDF, InputFormat.AUX, InputFormat.BCF)
_GROUPED: Final = (DuplicateClass.CONFIRMED, DuplicateClass.PROBABLE)


# -- shared helpers -------------------------------------------------------------------------------


def _first_family(record: BibRecord) -> str | None:
    for person in (*record.authors, *record.editors):
        if person.is_others:
            continue
        name = person.literal or " ".join(p for p in (person.von, person.family) if p)
        if name:
            return name
    return None


def display_key(record: BibRecord) -> str:
    """How a record is named in messages: its citation key, else its printed label, else the
    first author's family name and the year, else its logical key."""
    if record.key:
        return record.key
    if record.label:
        return record.label
    family = _first_family(record)
    if family:
        return f"{family} {record.issued.year}" if record.issued is not None else family
    return record.logical_key or record.record_id


def primary_records(document: Document, groups: Sequence[DuplicateGroup] = ()) -> tuple[BibRecord, ...]:
    """The bibliography whose internal consistency is judged: the ``.bib`` entries when any were
    given, else the keyed renderings (``.bbl`` items, hand-written ``thebibliography``), else the
    printed PDF references. Of each confirmed or probable duplicate group only the canonical
    member counts, so a duplicated entry does not weigh twice. In record order."""
    skipped = {
        m.record_id
        for g in groups
        if g.cls in _GROUPED
        for m in g.members
        if m.record_id != g.canonical_record_id
    }
    for kinds in (SOURCES, KEYED_RENDERINGS, frozenset({RecordSourceFormat.PDF_REFERENCE})):
        chosen = tuple(r for r in document.records if r.source_format in kinds and r.record_id not in skipped)
        if chosen:
            return chosen
    return ()


def printed_lists(document: Document) -> tuple[tuple[BibRecord, ...], ...]:
    """The printed reference lists, one per artifact, in record order: the PDF reference lists
    when a PDF was given, else the ``.bbl`` and ``thebibliography`` lists."""
    for kinds in (frozenset({RecordSourceFormat.PDF_REFERENCE}), KEYED_RENDERINGS):
        by_artifact: dict[str, list[BibRecord]] = {}
        for r in document.records:
            if r.source_format in kinds:
                by_artifact.setdefault(r.artifact_id, []).append(r)
        if by_artifact:
            return tuple(
                tuple(sorted(recs, key=lambda r: record_sort_key(r.record_id)))
                for _, recs in sorted(by_artifact.items())
            )
    return ()


def numeric_label(label: str | None) -> int | None:
    """The number of a numeric printed label (``[3]``, ``3.``, ``3``), else ``None``."""
    key = label_key(label)
    if key is None or not key.isdigit() or len(key) > 6:
        return None
    return int(key)


def known_keys(document: Document) -> dict[str, str] | None:
    """Casefolded key -> first key as written, over the keyed records (``.bib`` entries and keyed
    renderings); ``None`` when the run has no keyed bibliography."""
    keyed = [r for r in document.records if r.key and r.source_format is not RecordSourceFormat.PDF_REFERENCE]
    if not keyed:
        return None
    out: dict[str, str] = {}
    for r in keyed:
        assert r.key is not None
        out.setdefault(r.key.casefold(), r.key)
        out.setdefault(r.key, r.key)
    return out


def unresolved_keys(occ: CitationOccurrence, keys: Mapping[str, str] | None) -> tuple[str, ...]:
    """Sorted unique keys of ``occ`` that name no entry (the wildcard excluded); ``()`` when
    there is no keyed bibliography to judge against."""
    if keys is None:
        return ()
    missing = {k for k in occ.keys if k != WILDCARD and k not in keys and k.casefold() not in keys}
    return tuple(sorted(missing))


# -- author-year labels ----------------------------------------------------------------------------

_YEAR_RE: Final = re.compile(r"(?<!\d)((?:1[5-9]|20)\d\d)([a-z]?)(?![\da-z])")
_ETAL_RE: Final = re.compile(r"\bet\s*al\b\.?", re.IGNORECASE)
_LEAD_RE: Final = re.compile(r"^(?:e\.\s?g\.|i\.\s?e\.|see|cf\.)[,:]?\s+", re.IGNORECASE)
_NAME_SPLIT_RE: Final = re.compile(r"\s*(?:,\s*(?:and\s+|&\s*)?|\s+and\s+|\s*&\s*)\s*")


@dataclass(frozen=True, slots=True)
class AuthorYearLabel:
    """A printed author-year citation label (``Smith et al. (2019a)``): the family names as
    printed, whether the list ends in ``et al.``, the year and its disambiguation suffix."""

    families: tuple[str, ...]
    et_al: bool
    year: int
    suffix: str = ""


def parse_author_year_label(label: str) -> AuthorYearLabel | None:
    """Parse an author-year label; ``None`` when it names no author or no year."""
    text = " ".join(label.replace("~", " ").replace("\u00a0", " ").split())
    m = _YEAR_RE.search(text)
    if m is None:
        return None
    who = re.sub(r"[()\[\]]", " ", text[: m.start()])
    who = _LEAD_RE.sub("", " ".join(who.split())).strip(" ,;")
    et_al = _ETAL_RE.search(who) is not None
    who = _ETAL_RE.sub(" ", who).strip(" ,;")
    families = tuple(
        f for f in (p.strip(" ,;.") for p in _NAME_SPLIT_RE.split(who)) if any(c.isalpha() for c in f)
    )
    if not families:
        return None
    return AuthorYearLabel(families=families, et_al=et_al, year=int(m.group(1)), suffix=m.group(2))


def family_matches(printed: str, person: Person) -> bool:
    """Whether a printed family name denotes ``person`` (all name keys of the person; a printed
    name without its particles also matches)."""
    if person.is_others:
        return False
    folded = fold_name(printed)
    if not folded:
        return False
    keys = {k.family for k in name_keys(person).all}
    if person.family:
        keys.add(fold_name(person.family))
    if person.literal:
        keys.add(fold_name(person.literal))
    keys.discard("")
    if folded in keys:
        return True
    last = printed.split()[-1] if printed.split() else ""
    return bool(last) and fold_name(last) in keys


def first_person(record: BibRecord) -> Person | None:
    """The first named author, else the first named editor."""
    for person in (*record.authors, *record.editors):
        if not person.is_others:
            return person
    return None


@dataclass(frozen=True, slots=True)
class LabelMatch:
    """Result of :func:`match_author_year_label`: ``exact`` when author and year agree;
    ``record`` is the single reference matched (``None`` when several match)."""

    record: BibRecord | None
    exact: bool


def match_author_year_label(label: str, references: Sequence[BibRecord]) -> LabelMatch | None:
    """Match a printed author-year label against a reference list by first-author family and
    year. ``None`` when no reference has that first author."""
    parsed = parse_author_year_label(label)
    if parsed is None:
        return None
    candidates = []
    for r in references:
        person = first_person(r)
        if person is not None and family_matches(parsed.families[0], person):
            candidates.append(r)
    if not candidates:
        return None
    exact = [r for r in candidates if r.issued is not None and r.issued.year == parsed.year]
    if exact:
        return LabelMatch(record=exact[0] if len(exact) == 1 else None, exact=True)
    return LabelMatch(record=candidates[0] if len(candidates) == 1 else None, exact=False)


# -- PDF labels ------------------------------------------------------------------------------------

LabelStatus = Literal["resolved", "missing", "attributed"]


def pdf_label_status(
    label: str,
    references: Sequence[BibRecord],
    *,
    unresolved_targets: bool,
) -> LabelStatus:
    """Whether a printed citation label of a PDF names a reference of the PDF's own list.

    Numeric labels must be the number of a reference; a number that falls inside the printed
    numbering (at most the highest number of the list) but that no extracted reference carries,
    or any number when the extracted list does not number 1..N continuously
    (``numbering_gap``), is not judged: the reference is probably printed but was not
    separated by the extractor. Alphabetic labels (``Knu84``) must equal
    a reference's label. Author-year labels were matched by the extractor against the list; one
    it could not match (``unresolved_targets``: the citation carries the reason
    ``citation_target_unresolved``) is ``attributed`` when its author matches exactly one
    reference of another year, else ``missing``."""
    number = numeric_label(label)
    numbers = {n for n in (numeric_label(r.label) for r in references) if n is not None}
    if number is not None:
        if not numbers:
            return "resolved"  # an author-year list has no numbers to judge against
        if number in numbers:
            return "resolved"
        if number <= max(numbers) or _numbering_uncertain(references):
            return "resolved"  # inside a numbering the extractor did not recover in full
        return "missing"
    key = label_key(label)
    if key is not None and any(label_key(r.label) == key for r in references):
        return "resolved"
    if not unresolved_targets:
        return "resolved"
    match = match_author_year_label(label, references)
    if match is None:
        return "resolved" if numbers else "missing"
    if match.exact:
        return "resolved"
    return "attributed" if match.record is not None else "missing"


def _numbering_uncertain(references: Sequence[BibRecord]) -> bool:
    """Whether the extracted list's numbers are not the continuous sequence 1..N."""
    if any("numbering_gap" in r.uncertainty.reasons for r in references):
        return True
    numbers = sorted({n for n in (numeric_label(r.label) for r in references) if n is not None})
    return bool(numbers) and numbers != list(range(1, len(numbers) + 1))


# -- coverage over a document ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Coverage:
    """Coverage facts of one document (see the module docstring)."""

    unresolved: Mapping[str, tuple[str, ...]]
    cited_but_missing: tuple[str, ...]
    uncited: tuple[str, ...]
    findings: tuple[SubFinding, ...]


def _pdf_references(document: Document) -> dict[str, tuple[BibRecord, ...]]:
    out: dict[str, list[BibRecord]] = {}
    for r in document.records:
        if r.source_format is RecordSourceFormat.PDF_REFERENCE:
            out.setdefault(r.artifact_id[:16], []).append(r)
    return {k: tuple(v) for k, v in out.items()}


def _occurrence_unresolved(
    occ: CitationOccurrence,
    keys: Mapping[str, str] | None,
    references: Mapping[str, tuple[BibRecord, ...]],
) -> tuple[str, ...]:
    missing = set(unresolved_keys(occ, keys))
    if occ.via in PDF_VIAS:
        refs = references.get(occ.occurrence_id.split(":", 1)[0], ())
        flagged = "citation_target_unresolved" in occ.uncertainty.reasons
        if refs:
            for label in occ.labels:
                if pdf_label_status(label, refs, unresolved_targets=flagged) == "missing":
                    missing.add(label)
    return tuple(sorted(missing))


def no_citation_findings(document: Document) -> tuple[SubFinding, ...]:
    """CP-COV-003: one finding per kind of manuscript given when no citation was detected."""
    if document.citations:
        return ()
    findings: dict[str, SubFinding] = {}
    for art in document.artifacts:
        if art.format not in _MANUSCRIPT_FORMATS:
            continue
        if art.format in (InputFormat.LATEX, InputFormat.PDF) and art.role is not InputRole.MANUSCRIPT:
            continue
        if art.format is InputFormat.PDF:
            detail = (
                f"no numeric, author-year or linked citation was found in '{art.path}' "
                "(it may be image-only or use a citation form that is not recognized)"
            )
        elif art.format is InputFormat.LATEX:
            detail = f"no citation command was found in '{art.path}'"
        else:
            detail = f"'{art.path}' records no cited key"
        disc = art.format.value
        if disc not in findings:
            findings[disc] = SubFinding(
                discriminator=disc,
                message_args={"detail": detail},
                location=SourceLocation(artifact_id=art.artifact_id, path=art.path),
            )
    return tuple(findings[k] for k in sorted(findings))


def analyze_coverage(document: Document) -> Coverage:
    """Coverage facts of ``document`` (citations already resolved along the record links)."""
    keys = known_keys(document)
    references = _pdf_references(document)
    unresolved: dict[str, tuple[str, ...]] = {}
    for occ in sorted(document.citations, key=lambda c: occurrence_sort_key(c.occurrence_id)):
        unresolved[occ.occurrence_id] = _occurrence_unresolved(occ, keys, references)
    missing = sorted({k for v in unresolved.values() for k in v})
    uncited: list[str] = []
    if document.citations:
        cited_ids = {rid for c in document.citations for rid in c.resolved_record_ids}
        uncited = sorted({display_key(r) for r in document.records if r.record_id not in cited_ids})
    return Coverage(
        unresolved=unresolved,
        cited_but_missing=tuple(missing),
        uncited=tuple(uncited),
        findings=no_citation_findings(document),
    )
