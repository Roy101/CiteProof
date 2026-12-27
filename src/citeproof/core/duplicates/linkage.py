"""Pair classification (docs/research/11 sections 2.5 and 3.6; ARCHITECTURE.md section 23 step 2).

A candidate pair of :class:`DupRecord`\\ s is classified by the first rule that applies:

1. **Identifiers -> ``confirmed``.**
   * ``dup.same_doi@1``: the two records share a DOI (every reading of the entries' DOIs and
     the normalized ``doi`` view; arXiv DataCite DOIs count as arXiv ids) and their arXiv ids
     do not conflict;
   * ``dup.same_arxiv@1``: the same arXiv base id with compatible version classes (both
     preprints or both published; ``other`` / ``unknown`` are compatible with both) and no
     DOI conflict;
   * ``dup.registry_identical@1``: a registry ``is-identical-to`` relation.

   A shared DOI or arXiv id is not accepted when the metadata contradicts it: the titles
   compare ``diff``, the author lists are ``none`` or ``missing`` and the Fellegi-Sunter weight
   is below ``duplicates.lower``. One of the identifiers was then most likely copied onto the
   wrong entry; the pair is ``unrelated`` with the cannot-link ``doi.metadata_conflict`` /
   ``arxiv.metadata_conflict`` and the diagnostic ``shared-identifier-conflict`` (rule
   CP-DUP-009), so it is never grouped and no key is migrated.
2. **Related publications -> ``related``** (never merged):
   * registry evidence (:mod:`citeproof.core.duplicates.relations`): ``preprint_of``,
     ``erratum``, ``retraction_notice``, ``other_version``;
   * ``dup.notice_title@1``: exactly one title carries a notice marker (a leading ``Erratum``,
     ``Corrigendum``, ``Correction to``, ``Retraction note``, ... from the title-key notice
     grammar, or a trailing ``erratum`` / ``corrigendum`` / ``addendum`` / ``retraction
     note`` / ``retraction notice`` / ``expression of concern``) and the rest of that title
     has an Indel ratio of at least ``matching.title_near`` with the other title:
     ``retraction_notice`` for retraction, withdrawal and expression-of-concern markers, else
     ``erratum``. The notice is the source;
   * ``dup.same_arxiv_version@1``: the same arXiv id, one preprint and one published record
     (the published entry lists the preprint's eprint). The preprint is the source;
   * ``dup.preprint_heuristic@1``: exactly one record is a preprint, the other is published,
     the titles are ``exact`` or ``near`` and the author lists are compatible
     (``all_family`` / ``first_family``, or missing). The preprint is the source. A record
     that names a journal or proceedings other than a preprint server describes a published
     version, so it is never the preprint side, whatever its identifier resolves to;
   * ``dup.extended_version@1``: one record is a proceedings article and the other a journal
     article with a strictly later year (or the same year in a different venue with different
     or unknown pages), the titles are at least ``similar`` and the authors
     compatible; or exactly one title ends with an extended-version marker (``extended
     version``, ``full version``, ``long version``, ``extended abstract``) and the rest of the
     titles are ``near``. The conference (or unmarked) record is the source.
3. **Cannot-links -> ``unrelated``** (:func:`cannot_links`): ``doi.conflict`` (both records
   have DOIs and none is shared), ``arxiv.conflict`` (both have arXiv ids that differ),
   ``id.disjoint`` (both records carry identifiers, of different kinds, and share none: an
   arXiv id on one side and a DOI on the other name a preprint and a published version, or
   one of them is wrong; either way the entries are not shown to be one publication) and,
   for records that share no identifier, ``year.gap`` (``min |year_a - year_b|`` above
   ``duplicates.year_gap_cannot_link``). When an identifier conflict separates two records
   that would otherwise be ``probable`` (rule 4 below, vetoes included) the decision carries
   the ``identifier-conflict`` diagnostic (rule CP-DUP-008).
4. **Fellegi-Sunter -> ``probable``** (``dup.fs_probable@1``): the integer weight sum of the
   title, authors, year, venue and pages comparisons (:func:`compare_all` with the configured
   ``matching.weights``; the identifier comparison is shown but not summed) reaches
   ``duplicates.upper``, the titles are at least ``similar``, the author lists are not
   ``none``, and neither title carries a notice or extended-version marker the other lacks.
   A pair that passes this test but shows a sign of two distinct publications is vetoed: it is
   ``unrelated`` with a cannot-link (:func:`vetoes`), so it is never grouped, not even through
   a third record:

   * ``kind.conflict``: the work kinds belong to different families (article, book, chapter,
     thesis, report, dataset, software, standard, webpage; ``other`` / ``unknown`` match any),
     or a proceedings and a journal article in different venues, not on the same pages, that
     are not an extended version;
   * ``title.numbering``: the titles differ only in numerals or part markers
     (``Part I`` / ``Part II``, ``2D`` / ``3D``);
   * ``pages.conflict``: the same venue and volume with page ranges that do not overlap;
   * ``given.conflict``: an author whose family names agree has a different given-name
     initial (``Zhang, Wei`` / ``Zhang, Lei``).

Everything else is ``unrelated``. Every decision carries its six field comparisons, its
weight and the versioned rule ids that decided it.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from rapidfuzz import fuzz

from citeproof.config.models import DuplicatesConfig, MatchingConfig
from citeproof.core.duplicates.relations import RecordEvidence, RegistryRelation, registry_relation
from citeproof.core.matching.comparators import (
    WorkView,
    compare_all,
    entry_view,
    families_compatible,
    year_gap,
)
from citeproof.core.matching.constraints import version_class, version_classes_compatible
from citeproof.core.normalize.identifiers import arxiv_from_doi
from citeproof.core.normalize.pages import Pages, roman_value
from citeproof.core.normalize.titles import NOTICE_RE, TitleSource
from citeproof.core.normalize.venues import VenueIndex, is_preprint_venue
from citeproof.model.base import Millibits
from citeproof.model.duplicates import PairDecision
from citeproof.model.enums import DuplicateClass, RelatedKind, WorkKind
from citeproof.model.matching import FieldComparison
from citeproof.model.record import BibRecord

__all__ = [
    "ARXIV_CONFLICT",
    "DOI_CONFLICT",
    "EXTENDED_RULE",
    "FS_PROBABLE_RULE",
    "GIVEN_CONFLICT",
    "IDENTIFIER_CONFLICT",
    "ID_DISJOINT",
    "KIND_CONFLICT",
    "NOTICE_TITLE_RULE",
    "PAGES_CONFLICT",
    "PREPRINT_HEURISTIC_RULE",
    "SAME_ARXIV_RULE",
    "SAME_ARXIV_VERSION_RULE",
    "SAME_DOI_RULE",
    "SHARED_ID_CONFLICT",
    "TITLE_NUMBERING",
    "YEAR_GAP",
    "DupRecord",
    "PairOutcome",
    "cannot_links",
    "classify",
    "display_key",
    "dup_record",
    "fs_weight",
    "marker_of",
    "ordered_pair",
    "vetoes",
]

SAME_DOI_RULE: Final = "dup.same_doi@1"
SAME_ARXIV_RULE: Final = "dup.same_arxiv@1"
NOTICE_TITLE_RULE: Final = "dup.notice_title@1"
SAME_ARXIV_VERSION_RULE: Final = "dup.same_arxiv_version@1"
PREPRINT_HEURISTIC_RULE: Final = "dup.preprint_heuristic@1"
EXTENDED_RULE: Final = "dup.extended_version@1"
FS_PROBABLE_RULE: Final = "dup.fs_probable@1"
CANNOT_LINK_RULE: Final = "dup.cannot_link@1"

DOI_CONFLICT: Final = "doi.conflict"
ARXIV_CONFLICT: Final = "arxiv.conflict"
#: Both records carry identifiers of different kinds (a DOI only / an arXiv id only) and share none.
ID_DISJOINT: Final = "id.disjoint"
YEAR_GAP: Final = "year.gap"
KIND_CONFLICT: Final = "kind.conflict"
TITLE_NUMBERING: Final = "title.numbering"
PAGES_CONFLICT: Final = "pages.conflict"
GIVEN_CONFLICT: Final = "given.conflict"
DOI_METADATA_CONFLICT: Final = "doi.metadata_conflict"
ARXIV_METADATA_CONFLICT: Final = "arxiv.metadata_conflict"
#: Diagnostic of a pair that matches on metadata but is separated by conflicting identifiers.
IDENTIFIER_CONFLICT: Final = "identifier-conflict"
#: Diagnostic of a pair that shares an identifier although its metadata disagree.
SHARED_ID_CONFLICT: Final = "shared-identifier-conflict"

#: Notice words at the END of a title key (``X: Erratum`` -> ``x erratum``).
#: ``correction`` and a bare ``retraction`` are not trailing markers: titles such as "Quantum
#: error correction" end with them.
_TRAILING_NOTICE: Final = re.compile(
    r"\b(erratum|corrigendum|addendum|retraction note|retraction notice|expression of concern)$"
)
#: Extended-version markers at the end of a title key (``X (Extended Version)``).
_TRAILING_EXTENDED: Final = re.compile(
    r"\b(extended version|extended abstract|full version|long version|extended edition)$"
)
_RETRACTION_WORDS: Final = ("retraction", "withdrawal", "expression of concern", "editorial expression")

#: ``uncertain``: a group's name against a list of people, which says nothing either way.
_AUTHORS_COMPATIBLE: Final = frozenset({"all_family", "first_family", "missing", "uncertain"})
_TITLE_STRONG: Final = frozenset({"exact", "near"})
_TITLE_RELATED: Final = frozenset({"exact", "near", "similar"})
_SUMMED_FIELDS: Final = ("title", "authors", "year", "venue", "pages")
_AUTHORS_AGREE: Final = frozenset({"all_family", "first_family", "some_overlap", "uncertain"})

#: Work-kind families: two records of different families are distinct publications (a thesis
#: and the article drawn from it are versions, never the same entry). ``other``, ``unknown``
#: and ``notice`` (handled by the notice rules) are absent and match any kind.
_KIND_FAMILY: Final[Mapping[WorkKind, str]] = {
    WorkKind.JOURNAL_ARTICLE: "article",
    WorkKind.PROCEEDINGS_ARTICLE: "article",
    WorkKind.PREPRINT: "article",
    WorkKind.BOOK: "book",
    WorkKind.EDITED_BOOK: "book",
    WorkKind.BOOK_CHAPTER: "chapter",
    WorkKind.THESIS: "thesis",
    WorkKind.REPORT: "report",
    WorkKind.DATASET: "dataset",
    WorkKind.SOFTWARE: "software",
    WorkKind.STANDARD: "standard",
    WorkKind.WEBPAGE: "webpage",
}
#: Numerals in a title key: arabic numbers with an optional short suffix (``2``, ``2nd``,
#: ``3d``) and roman numerals up to 39 (``i`` ... ``xxxix``).
_ARABIC_TOKEN: Final = re.compile(r"^[0-9]+[a-z]{0,2}$")
_ROMAN_TOKEN: Final = re.compile(r"^x{0,3}(ix|iv|v?i{0,3})$")
#: Words that may accompany a numeral (``Part I``, ``Vol. 2``).
_PART_WORDS: Final = frozenset(
    {"part", "pt", "vol", "volume", "no", "number", "chapter", "section", "series"}
)


@dataclass(frozen=True, slots=True)
class DupRecord:
    """The duplicate-detection view of one bibliography record.

    ``dois`` are every DOI reading of the record except arXiv DataCite DOIs, which become
    ``arxiv`` (the arXiv base id). ``kind`` is the work kind used for version classes (the
    resolved kind when the record was verified). ``title`` is the first title key.
    """

    record_id: str
    key: str | None
    logical_key: str
    view: WorkView
    kind: WorkKind
    dois: tuple[str, ...]
    arxiv: str | None
    title: str
    evidence: RecordEvidence | None = None
    #: The record names a journal or proceedings other than a preprint server.
    names_published_venue: bool = False

    @property
    def id_keys(self) -> tuple[str, ...]:
        keys = [f"doi:{d}" for d in self.dois]
        if self.arxiv:
            keys.append(f"arxiv:{self.arxiv}")
        return tuple(sorted(keys))

    @property
    def is_preprint(self) -> bool:
        return self.kind is WorkKind.PREPRINT

    @property
    def is_published(self) -> bool:
        return version_class(self.kind) == "published"


def display_key(record: DupRecord | BibRecord) -> str:
    """The key shown for a record: its citation key, else its logical key, else its id."""
    if record.key:
        return record.key
    logical = record.logical_key
    return logical if logical else record.record_id


def dup_record(record: BibRecord, kind: WorkKind, evidence: RecordEvidence | None = None) -> DupRecord:
    """Build the :class:`DupRecord` of ``record`` with the work kind ``kind`` (the evidence's
    resolved kind wins when it is known)."""
    effective = kind
    if evidence is not None and evidence.work_kind is not WorkKind.UNKNOWN:
        effective = evidence.work_kind
    view = entry_view(record, effective)
    dois: set[str] = set()
    arxiv = view.arxiv
    for d in view.dois:
        ax = arxiv_from_doi(d)
        if ax is not None:
            arxiv = arxiv or ax.base
        else:
            dois.add(d)
    return DupRecord(
        record_id=record.record_id,
        key=record.key,
        logical_key=record.logical_key
        or (f"key:{record.key.casefold()}" if record.key else record.record_id),
        view=view,
        kind=effective,
        dois=tuple(sorted(dois)),
        arxiv=arxiv,
        title=view.title_keys[0] if view.title_keys else "",
        evidence=evidence,
        names_published_venue=_names_published_venue(record),
    )


def _names_published_venue(record: BibRecord) -> bool:
    for name in ("journal", "journaltitle", "booktitle"):
        value = record.field_value(name)
        if value and value.strip() and not is_preprint_venue(value, TitleSource.PLAIN):
            return True
    return False


def ordered_pair(a: DupRecord, b: DupRecord) -> tuple[DupRecord, DupRecord]:
    """``(a, b)`` ordered by record id (the order of :class:`PairDecision`)."""
    return (a, b) if a.record_id < b.record_id else (b, a)


# -- markers -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Marker:
    kind: str  # "notice" | "extended"
    word: str
    rest: str


def marker_of(title: str) -> _Marker | None:
    """The notice or extended-version marker of a title key and the rest of the title."""
    if not title:
        return None
    m = NOTICE_RE.match(title)
    if m is not None:
        rest = title[m.end() :].strip()
        if rest.startswith("to "):
            rest = rest[3:]
        if rest:
            return _Marker("notice", " ".join(m.group(1).split()), rest)
    m2 = _TRAILING_NOTICE.search(title)
    if m2 is not None and m2.start() > 0:
        return _Marker("notice", m2.group(1), title[: m2.start()].strip())
    m3 = _TRAILING_EXTENDED.search(title)
    if m3 is not None and m3.start() > 0:
        return _Marker("extended", m3.group(1), title[: m3.start()].strip())
    return None


def _ratio(a: str, b: str) -> float:
    return round(fuzz.ratio(a, b, processor=None) / 100.0, 6)


# -- predicates --------------------------------------------------------------------------------


def _shares_identifier(a: DupRecord, b: DupRecord) -> bool:
    return bool(set(a.dois) & set(b.dois)) or (a.arxiv is not None and a.arxiv == b.arxiv)


def cannot_links(
    a: DupRecord, b: DupRecord, cfg: DuplicatesConfig, *, identifier_bridge: bool = False
) -> tuple[str, ...]:
    """The cannot-link constraints violated by ``a`` and ``b``, sorted. Evaluated for every
    member pair at merge time, independently of blocking. ``identifier_bridge``: another entry
    of the population carries an identifier of each, which ties disjoint identifiers of
    different kinds together (no ``id.disjoint``)."""
    out: list[str] = []
    if a.dois and b.dois and not set(a.dois) & set(b.dois):
        out.append(DOI_CONFLICT)
    if a.arxiv and b.arxiv and a.arxiv != b.arxiv:
        out.append(ARXIV_CONFLICT)
    if not out and not identifier_bridge and a.id_keys and b.id_keys and not set(a.id_keys) & set(b.id_keys):
        out.append(ID_DISJOINT)
    if not _shares_identifier(a, b):
        gap = year_gap(a.view, b.view)
        if gap is not None and gap > cfg.year_gap_cannot_link:
            out.append(YEAR_GAP)
    return tuple(sorted(out))


def fs_weight(comparisons: Sequence[FieldComparison]) -> Millibits:
    """The Fellegi-Sunter weight: the sum of the title, authors, year, venue and pages weights."""
    return sum(c.weight for c in comparisons if c.field in _SUMMED_FIELDS)


@dataclass(frozen=True, slots=True)
class PairOutcome:
    """A classified pair: the decision plus the source record id of a related pair."""

    decision: PairDecision
    source: str | None = None


def _levels(comparisons: Sequence[FieldComparison]) -> Mapping[str, str]:
    return {c.field: c.level for c in comparisons}


def _decision(
    a: DupRecord,
    b: DupRecord,
    cls: DuplicateClass,
    comparisons: tuple[FieldComparison, ...],
    weight: int,
    rules: Sequence[str],
    *,
    related: RelatedKind | None = None,
    cannot: Sequence[str] = (),
    diagnostics: Sequence[str] = (),
    relation: RegistryRelation | None = None,
) -> PairDecision:
    return PairDecision.model_validate(
        {
            "a": a.record_id,
            "b": b.record_id,
            "class": cls,
            "related_kind": related,
            "rule_ids": tuple(sorted(set(rules))),
            "comparisons": comparisons,
            "fs_weight": weight,
            "cannot_links": tuple(sorted(set(cannot))),
            "diagnostics": tuple(sorted(set(diagnostics))),
            "evidence": relation.evidence if relation is not None else (),
        }
    )


def _notice_relation(a: DupRecord, b: DupRecord, mcfg: MatchingConfig) -> tuple[RelatedKind, str] | None:
    ma, mb = marker_of(a.title), marker_of(b.title)
    na = ma is not None and ma.kind == "notice"
    nb = mb is not None and mb.kind == "notice"
    if na == nb:
        return None
    notice, marker, other = (a, ma, b) if na else (b, mb, a)
    assert marker is not None
    if not other.title or _ratio(marker.rest, other.title) < mcfg.title_near:
        return None
    retraction = marker.word.startswith(_RETRACTION_WORDS)
    return (RelatedKind.RETRACTION_NOTICE if retraction else RelatedKind.ERRATUM), notice.record_id


def _distinct_venue_and_pages(levels: Mapping[str, str]) -> bool:
    return levels["venue"] == "diff" and levels["pages"] != "same"


def _extended_relation(
    a: DupRecord, b: DupRecord, levels: Mapping[str, str], mcfg: MatchingConfig
) -> str | None:
    """Source record id of an extended-version pair, else ``None``."""
    if levels["authors"] not in _AUTHORS_COMPATIBLE:
        return None
    ma, mb = marker_of(a.title), marker_of(b.title)
    ea = ma is not None and ma.kind == "extended"
    eb = mb is not None and mb.kind == "extended"
    if ea != eb:
        marker, other = (ma, b) if ea else (mb, a)
        assert marker is not None
        if other.title and _ratio(marker.rest, other.title) >= mcfg.title_near:
            return other.record_id
        return None
    kinds = {a.kind, b.kind}
    if kinds != {WorkKind.PROCEEDINGS_ARTICLE, WorkKind.JOURNAL_ARTICLE}:
        return None
    if levels["title"] not in _TITLE_RELATED:
        return None
    conf, jour = (a, b) if a.kind is WorkKind.PROCEEDINGS_ARTICLE else (b, a)
    if not conf.view.years or not jour.view.years:
        return None
    if min(jour.view.years) > max(conf.view.years):
        return conf.record_id
    # The same year in different venues and on different pages: the journal article extends
    # the conference paper (identical pages point to one paper entered with two venues).
    if _distinct_venue_and_pages(levels) and min(jour.view.years) >= max(conf.view.years):
        return conf.record_id
    return None


def _marker_mismatch(a: DupRecord, b: DupRecord) -> bool:
    ma, mb = marker_of(a.title), marker_of(b.title)
    return (ma.kind if ma else None) != (mb.kind if mb else None)


def _numeral(token: str) -> bool:
    return bool(token) and (_ARABIC_TOKEN.match(token) is not None or _ROMAN_TOKEN.match(token) is not None)


def _title_numbering_differs(a: str, b: str) -> bool:
    """The title keys differ only in numerals or part markers, and each side has a numeral
    the other lacks (``part i`` / ``part ii``, ``in 2d`` / ``in 3d``)."""
    ta, tb = a.split(), b.split()
    if not ta or not tb or ta == tb:
        return False
    only_a = [t for t in ta if t not in tb]
    only_b = [t for t in tb if t not in ta]
    rest = [t for t in (*only_a, *only_b) if not _numeral(t)]
    if any(t not in _PART_WORDS for t in rest):
        return False
    return any(_numeral(t) for t in only_a) and any(_numeral(t) for t in only_b)


def _page_span(pages: Pages | None) -> tuple[int, int] | None:
    """The arabic page span ``(first, last)`` of a range or single page, else ``None``."""
    if pages is None or pages.kind not in ("range", "single") or pages.first is None:
        return None
    first, last = pages.first, pages.last or pages.first
    if first.isdigit() and last.isdigit():
        lo, hi = int(first), int(last)
    else:
        rl, rh = roman_value(first), roman_value(last)
        if rl is None or rh is None:
            return None
        lo, hi = rl, rh
    return (lo, hi) if lo <= hi else None


def _pages_disjoint(a: DupRecord, b: DupRecord, levels: Mapping[str, str]) -> bool:
    if levels["pages"] != "diff" or levels["venue"] != "same":
        return False
    va, vb = a.view.volume, b.view.volume
    if not va or not vb or va.strip().casefold() != vb.strip().casefold():
        return False
    sa, sb = _page_span(a.view.pages), _page_span(b.view.pages)
    if sa is None or sb is None:
        return False
    return sa[1] < sb[0] or sb[1] < sa[0]


def _initial(given: str | None) -> str | None:
    if not given:
        return None
    for ch in unicodedata.normalize("NFKD", given):
        if ch.isalpha():
            return ch.casefold()
    return None


def _given_names_conflict(a: DupRecord, b: DupRecord) -> bool:
    """An aligned author with agreeing family names has a different given-name initial."""
    pa, pb = a.view.authors, b.view.authors
    fa, fb = a.view.author_families, b.view.author_families
    n = min(len(pa), len(pb), len(fa), len(fb))
    for i in range(n):
        if not families_compatible(fa[i], fb[i]):
            continue
        ia, ib = _initial(pa[i].given), _initial(pb[i].given)
        if ia is not None and ib is not None and ia != ib:
            return True
    return False


def _kinds_conflict(a: DupRecord, b: DupRecord, levels: Mapping[str, str]) -> bool:
    fa, fb = _KIND_FAMILY.get(a.kind), _KIND_FAMILY.get(b.kind)
    if fa is not None and fb is not None and fa != fb:
        return True
    # A proceedings paper and a journal article in different venues are different publications
    # (an extended version, when the years allow, is recognized before this check).
    return {a.kind, b.kind} == {
        WorkKind.PROCEEDINGS_ARTICLE,
        WorkKind.JOURNAL_ARTICLE,
    } and _distinct_venue_and_pages(levels)


def vetoes(a: DupRecord, b: DupRecord, levels: Mapping[str, str]) -> tuple[str, ...]:
    """The signs of two distinct publications in a pair that matches on metadata, sorted
    (see the module docstring, rule 4)."""
    out: list[str] = []
    if _kinds_conflict(a, b, levels):
        out.append(KIND_CONFLICT)
    if _title_numbering_differs(a.title, b.title):
        out.append(TITLE_NUMBERING)
    if _pages_disjoint(a, b, levels):
        out.append(PAGES_CONFLICT)
    if _given_names_conflict(a, b):
        out.append(GIVEN_CONFLICT)
    return tuple(sorted(out))


def _metadata_match(a: DupRecord, b: DupRecord, levels: Mapping[str, str], weight: int, upper: int) -> bool:
    """The Fellegi-Sunter match test of rule 4 (before vetoes)."""
    return (
        weight >= upper
        and levels["title"] in _TITLE_RELATED
        and levels["authors"] != "none"
        and not _marker_mismatch(a, b)
    )


def _contradicts_identifier(levels: Mapping[str, str], weight: int, cfg: DuplicatesConfig) -> bool:
    """The metadata of a pair sharing an identifier say it is two different works."""
    return levels["title"] == "diff" and levels["authors"] not in _AUTHORS_AGREE and weight < cfg.lower


def classify(
    a: DupRecord,
    b: DupRecord,
    cfg: DuplicatesConfig,
    mcfg: MatchingConfig,
    *,
    venue_index: VenueIndex | None = None,
    identifier_bridge: bool = False,
) -> PairOutcome:
    """Classify the pair ``{a, b}`` (in any order; the decision is ordered by record id).
    ``identifier_bridge`` is passed to :func:`cannot_links`."""
    a, b = ordered_pair(a, b)
    if a.record_id == b.record_id:
        raise ValueError("a record cannot be paired with itself")
    comparisons = compare_all(a.view, b.view, mcfg, index=venue_index)
    weight = fs_weight(comparisons)
    levels = _levels(comparisons)
    cannot = cannot_links(a, b, cfg, identifier_bridge=identifier_bridge)
    id_conflict = DOI_CONFLICT in cannot or ARXIV_CONFLICT in cannot

    # 1. identifiers
    shared_doi = set(a.dois) & set(b.dois)
    same_arxiv = a.arxiv is not None and a.arxiv == b.arxiv
    if (shared_doi or same_arxiv) and _contradicts_identifier(levels, weight, cfg):
        conflict = DOI_METADATA_CONFLICT if shared_doi else ARXIV_METADATA_CONFLICT
        return PairOutcome(
            _decision(
                a,
                b,
                DuplicateClass.UNRELATED,
                comparisons,
                weight,
                [CANNOT_LINK_RULE],
                cannot=[*cannot, conflict],
                diagnostics=[SHARED_ID_CONFLICT],
            )
        )
    if shared_doi and ARXIV_CONFLICT not in cannot:
        return PairOutcome(_decision(a, b, DuplicateClass.CONFIRMED, comparisons, weight, [SAME_DOI_RULE]))
    compatible_versions = version_classes_compatible(version_class(a.kind), version_class(b.kind))
    if same_arxiv and compatible_versions and DOI_CONFLICT not in cannot:
        return PairOutcome(_decision(a, b, DuplicateClass.CONFIRMED, comparisons, weight, [SAME_ARXIV_RULE]))
    relation = registry_relation(a.evidence, b.evidence)
    if relation is not None and relation.kind == "identical" and not id_conflict:
        return PairOutcome(
            _decision(
                a, b, DuplicateClass.CONFIRMED, comparisons, weight, [relation.rule_id], relation=relation
            )
        )

    # 2. related publications
    if relation is not None and isinstance(relation.kind, RelatedKind):
        return PairOutcome(
            _decision(
                a,
                b,
                DuplicateClass.RELATED,
                comparisons,
                weight,
                [relation.rule_id],
                related=relation.kind,
                relation=relation,
            ),
            source=relation.source,
        )
    notice = _notice_relation(a, b, mcfg)
    if notice is not None:
        kind, source = notice
        return PairOutcome(
            _decision(a, b, DuplicateClass.RELATED, comparisons, weight, [NOTICE_TITLE_RULE], related=kind),
            source=source,
        )
    if a.is_preprint != b.is_preprint and (a.is_published or b.is_published):
        pre = a if a.is_preprint else b
        if same_arxiv:
            return PairOutcome(
                _decision(
                    a,
                    b,
                    DuplicateClass.RELATED,
                    comparisons,
                    weight,
                    [SAME_ARXIV_VERSION_RULE],
                    related=RelatedKind.PREPRINT_OF,
                ),
                source=pre.record_id,
            )
        if (
            levels["title"] in _TITLE_STRONG
            and levels["authors"] in _AUTHORS_COMPATIBLE
            and not pre.names_published_venue
        ):
            return PairOutcome(
                _decision(
                    a,
                    b,
                    DuplicateClass.RELATED,
                    comparisons,
                    weight,
                    [PREPRINT_HEURISTIC_RULE],
                    related=RelatedKind.PREPRINT_OF,
                ),
                source=pre.record_id,
            )
    extended_source = _extended_relation(a, b, levels, mcfg)
    if extended_source is not None:
        return PairOutcome(
            _decision(
                a,
                b,
                DuplicateClass.RELATED,
                comparisons,
                weight,
                [EXTENDED_RULE],
                related=RelatedKind.EXTENDED_VERSION,
            ),
            source=extended_source,
        )

    # 3. cannot-links
    matches = _metadata_match(a, b, levels, weight, cfg.upper)
    vetoed = vetoes(a, b, levels) if matches else ()
    if cannot:
        separated_by_ids = id_conflict or ID_DISJOINT in cannot
        diagnostics = [IDENTIFIER_CONFLICT] if separated_by_ids and matches and not vetoed else []
        return PairOutcome(
            _decision(
                a,
                b,
                DuplicateClass.UNRELATED,
                comparisons,
                weight,
                [CANNOT_LINK_RULE],
                cannot=cannot,
                diagnostics=diagnostics,
            )
        )

    # 4. Fellegi-Sunter
    if matches and vetoed:
        return PairOutcome(
            _decision(a, b, DuplicateClass.UNRELATED, comparisons, weight, [CANNOT_LINK_RULE], cannot=vetoed)
        )
    if matches:
        return PairOutcome(_decision(a, b, DuplicateClass.PROBABLE, comparisons, weight, [FS_PROBABLE_RULE]))
    return PairOutcome(_decision(a, b, DuplicateClass.UNRELATED, comparisons, weight, []))
