"""Stage 'consistency': Coverage, abbreviations, author formatting, capitalization, ordering,
attribution -> citation/document facts.

The stage runs after alignment (citations already resolve along the record links) and after
duplicate detection, and before the rule pass. It computes, with the pure analyses of
:mod:`citeproof.core.consistency`:

* per citation (``citation_facts``, sorted by occurrence id): the base facts of
  :func:`citeproof.core.rules.context.citation_facts`, with the unresolved keys and labels of
  :mod:`~citeproof.core.consistency.coverage` (the ``\\nocite{*}`` wildcard is never
  unresolved), the first-citation order violations and group sortedness of
  :mod:`~citeproof.core.consistency.ordering`, and the attribution mismatches of
  :mod:`~citeproof.core.consistency.attribution`;
* for the document (``document_facts``): cited-but-missing and uncited references, the number
  of numeric order violations, the venue abbreviation and author format mixes, and the stage
  findings ``coverage.no_citations``, ``consistency.title_case_mix``,
  ``consistency.venue_name_variants``, ``consistency.author_name_variants``,
  ``consistency.numbering_gap``, ``consistency.duplicate_label`` and ``consistency.sort_order``.

The bibliography-wide checks look at the ``.bib`` entries when any were given (else the
``.bbl`` items, else the printed references), counting each confirmed or probable duplicate
group once (``ConsistencyIn.groups``). ``venue_index`` is the packaged venue abbreviation
index; without it venue forms are judged by their spelling alone.
"""

from __future__ import annotations

from dataclasses import dataclass

from citeproof.core.consistency.abbreviations import (
    VENUE_NAME_VARIANTS,
    venue_abbreviation_mix,
    venue_name_variants,
)
from citeproof.core.consistency.attribution import attribution_mismatches
from citeproof.core.consistency.authors import AUTHOR_NAME_VARIANTS, author_format_mix, author_name_variants
from citeproof.core.consistency.capitalization import TITLE_CASE_MIX, title_case_mix
from citeproof.core.consistency.coverage import NO_CITATIONS, analyze_coverage, primary_records
from citeproof.core.consistency.ordering import analyze_ordering
from citeproof.core.normalize.venues import VenueIndex
from citeproof.core.rules.context import citation_facts
from citeproof.model.citation import occurrence_sort_key
from citeproof.model.document import Document
from citeproof.model.duplicates import DuplicateGroup
from citeproof.model.links import RecordLink
from citeproof.model.rules_context import CitationFacts, DocumentFacts, SubFinding
from citeproof.pipeline.context import RunContext

__all__ = ["ConsistencyIn", "ConsistencyOut", "consistency_facts", "run"]


@dataclass(frozen=True, slots=True)
class ConsistencyIn:
    document: Document
    links: tuple[RecordLink, ...]
    groups: tuple[DuplicateGroup, ...]
    venue_index: VenueIndex | None = None


@dataclass(frozen=True, slots=True)
class ConsistencyOut:
    document_facts: DocumentFacts
    citation_facts: tuple[tuple[str, CitationFacts], ...]  # (occurrence_id, facts), sorted


def consistency_facts(
    document: Document,
    links: tuple[RecordLink, ...] = (),
    groups: tuple[DuplicateGroup, ...] = (),
    venue_index: VenueIndex | None = None,
) -> ConsistencyOut:
    """Every consistency fact of ``document`` (pure)."""
    coverage = analyze_coverage(document)
    ordering = analyze_ordering(document, links)
    attribution = attribution_mismatches(document, links)
    record_keys = [r.key for r in document.records if r.key]

    citations: list[tuple[str, CitationFacts]] = []
    for occ in sorted(document.citations, key=lambda c: occurrence_sort_key(c.occurrence_id)):
        base = citation_facts(occ, record_keys)
        unresolved = coverage.unresolved.get(occ.occurrence_id, ())
        violations = ordering.violations.get(occ.occurrence_id, ())
        facts = CitationFacts.model_validate(
            {
                **base.model_dump(),
                "unresolved_keys": unresolved,
                "resolved": bool(occ.resolved_record_ids) and not unresolved,
                "order_violation_labels": tuple(str(n) for n in violations),
                "labels_sorted": ordering.sorted_labels.get(occ.occurrence_id),
                "attribution_mismatches": attribution.get(occ.occurrence_id, ()),
            }
        )
        citations.append((occ.occurrence_id, facts))

    population = primary_records(document, groups)
    findings: dict[str, tuple[SubFinding, ...]] = {
        NO_CITATIONS: coverage.findings,
        TITLE_CASE_MIX: title_case_mix(population),
        VENUE_NAME_VARIANTS: venue_name_variants(population, venue_index),
        AUTHOR_NAME_VARIANTS: author_name_variants(population),
        **ordering.findings,
    }
    document_facts = DocumentFacts(
        record_count=len(document.records),
        citation_count=len(document.citations),
        cited_but_missing=coverage.cited_but_missing,
        uncited=coverage.uncited,
        numeric_order_violations=ordering.violation_count,
        style=document.detected_style.name if document.detected_style is not None else None,
        stage_findings={
            code: tuple(sorted(items, key=lambda s: s.discriminator))
            for code, items in sorted(findings.items())
            if items
        },
        venue_abbreviation_mix=venue_abbreviation_mix(population, venue_index),
        author_format_mix=author_format_mix(population),
    )
    return ConsistencyOut(document_facts=document_facts, citation_facts=tuple(citations))


def run(ctx: RunContext, inp: ConsistencyIn) -> ConsistencyOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    return consistency_facts(inp.document, inp.links, inp.groups, inp.venue_index)
