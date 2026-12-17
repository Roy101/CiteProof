"""Explicitly detectable author/year attribution mismatches between in-text author-year citations
and the referenced entry (no semantic claim checking).

Only the printed author-year text of a citation is compared, never what the citing sentence
claims. The printed text of a citation is known in two ways:

* **PDF citations** carry their printed labels (``Smith et al. 2019``). Each label is matched
  against the PDF's own reference list by first-author family name and year
  (:func:`~citeproof.core.consistency.coverage.match_author_year_label`):

  - a label the extractor could not resolve (reason ``citation_target_unresolved``) whose
    first author matches exactly one reference of another year disagrees with that
    reference's **year** ("Smith (2019)" citing Smith 2020);
  - the reference a label names is compared with every ``.bib`` entry aligned to it
    (:class:`~citeproof.model.links.RecordLink`): a different first author or year means the
    printed citation and the bibliography disagree.

* **LaTeX citations** (``\\cite``-family commands, ``.aux``, ``.bcf``) print the author-year
  label that the ``.bbl`` (or a hand-written ``thebibliography``) gives the cited key:
  natbib's ``Short(Year)Long``, apacite and harvard labels. A label that disagrees with the
  ``.bib`` entry of the same key (a stale ``.bbl`` or a hand-written label) is a mismatch.

The family name is compared with every name key of the entry's first author (particles,
German transliteration and the name without particles), and a corporate name with its folded
literal. Years are compared as integers (the ``a``/``b`` suffix is ignored).

Facts: ``CitationFacts.attribution_mismatches`` holds sorted ``'<cited key>:<author|year>'``
items, read by the ``consistency.attribution`` check (rule CP-CONS-004).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Final, Literal

from citeproof.core.consistency.alignment import KEYED_RENDERINGS, SOURCES
from citeproof.core.consistency.coverage import (
    PDF_VIAS,
    WILDCARD,
    AuthorYearLabel,
    display_key,
    family_matches,
    first_person,
    match_author_year_label,
    parse_author_year_label,
)
from citeproof.model.citation import CitationOccurrence, occurrence_sort_key
from citeproof.model.document import Document
from citeproof.model.enums import RecordSourceFormat
from citeproof.model.links import RecordLink
from citeproof.model.record import BibRecord

__all__ = [
    "ASPECTS",
    "Aspect",
    "attribution_mismatches",
    "compare_label",
    "mismatch_item",
    "split_mismatch_item",
]

Aspect = Literal["author", "year"]
#: The aspects compared, in report order.
ASPECTS: Final[tuple[Aspect, ...]] = ("author", "year")


def mismatch_item(cited_key: str, aspect: Aspect) -> str:
    """The fact item ``'<cited key>:<aspect>'``."""
    return f"{cited_key}:{aspect}"


def split_mismatch_item(item: str) -> tuple[str, str]:
    """``(cited key, aspect)`` of a fact item (the key may itself contain ``:``)."""
    key, _, aspect = item.rpartition(":")
    return (key, aspect) if key else (item, "")


def compare_label(label: AuthorYearLabel, record: BibRecord) -> tuple[Aspect, ...]:
    """The aspects in which a printed author-year label disagrees with ``record``. An aspect
    the record does not state (no named author, no year) is never a disagreement."""
    out: list[Aspect] = []
    person = first_person(record)
    if person is not None and not family_matches(label.families[0], person):
        out.append("author")
    if record.issued is not None and record.issued.year != label.year:
        out.append("year")
    return tuple(out)


def _linked_sources(
    links: Iterable[RecordLink], by_id: Mapping[str, BibRecord]
) -> dict[str, list[BibRecord]]:
    """Rendering record id -> the ``.bib`` entries aligned to it."""
    out: dict[str, list[BibRecord]] = {}
    for link in links:
        left = by_id.get(link.left_record_id)
        if left is None or left.source_format not in SOURCES:
            continue
        out.setdefault(link.right_record_id, []).append(left)
    return out


def _pdf_mismatches(
    occ: CitationOccurrence,
    references: Sequence[BibRecord],
    sources_of: Mapping[str, list[BibRecord]],
) -> set[str]:
    items: set[str] = set()
    unresolved = "citation_target_unresolved" in occ.uncertainty.reasons
    resolved = set(occ.resolved_record_ids)
    for label in occ.labels:
        parsed = parse_author_year_label(label)
        if parsed is None:
            continue
        match = match_author_year_label(label, references)
        if match is None or match.record is None:
            continue
        reference = match.record
        if not match.exact:
            if not unresolved:
                continue
            items.add(mismatch_item(display_key(reference), "year"))
        elif reference.record_id not in resolved:
            continue
        for source in sources_of.get(reference.record_id, ()):
            for aspect in compare_label(parsed, source):
                items.add(mismatch_item(display_key(source), aspect))
    return items


def _latex_mismatches(
    occ: CitationOccurrence,
    renderings: Mapping[str, list[BibRecord]],
    sources: Mapping[str, list[BibRecord]],
) -> set[str]:
    items: set[str] = set()
    for key in occ.keys:
        if key == WILDCARD:
            continue
        folded = key.casefold()
        for item in renderings.get(folded, ()):
            parsed = parse_author_year_label(item.label or "")
            if parsed is None:
                continue
            for source in sources.get(folded, ()):
                for aspect in compare_label(parsed, source):
                    items.add(mismatch_item(display_key(source), aspect))
    return items


def attribution_mismatches(
    document: Document, links: Sequence[RecordLink] = ()
) -> dict[str, tuple[str, ...]]:
    """Occurrence id -> sorted mismatch items, for every citation of ``document`` (an empty
    tuple when nothing disagrees)."""
    by_id = {r.record_id: r for r in document.records}
    sources_of = _linked_sources(links, by_id)
    references: dict[str, list[BibRecord]] = {}
    renderings: dict[str, list[BibRecord]] = {}
    sources: dict[str, list[BibRecord]] = {}
    for r in document.records:
        if r.source_format is RecordSourceFormat.PDF_REFERENCE:
            references.setdefault(r.artifact_id[:16], []).append(r)
        elif r.key and r.source_format in KEYED_RENDERINGS:
            renderings.setdefault(r.key.casefold(), []).append(r)
        elif r.key and r.source_format in SOURCES:
            sources.setdefault(r.key.casefold(), []).append(r)
    out: dict[str, tuple[str, ...]] = {}
    for occ in sorted(document.citations, key=lambda c: occurrence_sort_key(c.occurrence_id)):
        if occ.via in PDF_VIAS:
            refs = references.get(occ.occurrence_id.split(":", 1)[0], [])
            items = _pdf_mismatches(occ, refs, sources_of)
        else:
            items = _latex_mismatches(occ, renderings, sources)
        out[occ.occurrence_id] = tuple(sorted(items))
    return out
