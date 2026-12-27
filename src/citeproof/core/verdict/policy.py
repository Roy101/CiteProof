"""The verdict decision table (VERIFICATION_PROTOCOL.md sections 3, 4, 7 and 13; ARCHITECTURE.md
section 5.7).

:func:`decide` turns one entry's resolution (section 12), its provider calls and their evidence
into a :class:`~citeproof.model.verdict.VerificationResult`. It is pure and deterministic. The
first matching row wins and the trace records it (``verdict.table@1``):

==  ==========================================================================  ======================
#   Condition                                                                   Verdict
==  ==========================================================================  ======================
1   no coverage row, or every row ``unavailable``                               NOT_CHECKED
2   two identifiers of the entry resolve to different, not version-related      IDENTIFIER_CONFLICT
    clusters whose records cannot-link (title below ``title_floor``, year
    gap beyond ``year_tolerance`` for strict kinds, or no shared author family)
3   ``id.resolves_to_other_work`` was emitted                                   ID_POINTS_ELSEWHERE
4   ``hybrid.*`` was emitted (H1 or H2)                                         HYBRID_SUSPECTED
5   the best MATCH has a competitor within ``ambiguity_margin`` (section 12.3)  AMBIGUOUS
6   the best is a MATCH without field differences                              VERIFIED
7   the best is a MATCH and every difference is correctable                    VERIFIED_WITH_CORRECTIONS
8   the best is a MATCH, or a POSSIBLE retrieved by the entry's own identifier,  METADATA_MISMATCH
    with an identity-relevant difference
9   no MATCH, and fewer reachable relevant registries than required, or an     UNRESOLVED
    entry identifier could not be checked
10  section 7.2 (a)-(f)                                                         LIKELY_FABRICATED
11  otherwise                                                                   UNVERIFIED
==  ==========================================================================  ======================

**Row 9, required coverage.** ``min(min_reachable_providers, relevant registries of the work
kind)`` reachable providers (:func:`~citeproof.core.verdict.signals.required_reachable`). A kind
with fewer than two relevant registries (books, theses, software, ...) therefore falls through to
``UNVERIFIED`` when nothing was found (rule A7) instead of being permanently ``UNRESOLVED``; it
can never reach row 10, which needs ``min_reachable_providers`` reachable registries.

**Field differences** (section 3, :func:`field_differences`). The *adopted set* (section 14.1) is
the best candidate plus every candidate of the same work cluster that is a MATCH or was retrieved
by the entry's own identifier. A field's adopted value comes from the first source in the
authority order (Crossref cluster: crossref, openalex, dblp; DataCite cluster: datacite, arxiv,
openalex, dblp; otherwise dblp, openalex, crossref, datacite; other providers after these, by
name), except that an aggregator (OpenAlex, Semantic Scholar) never supplies a value alone
(``verdict.aggregator_values@1``, rule A21): such a value is withheld, and a record whose only
identity-relevant differences are of that kind is not linked. The entry already agreeing with
any source of the adopted set is not a difference (section 14.2). Compared fields: ``title``,
``author``, ``year``, the container (``journal`` / ``booktitle``), ``volume``, ``number``,
``pages``, ``publisher``, ``doi`` and ``@type``. When the best candidate's version class is
incompatible with the entry's, the version-specific fields (container, volume, number, pages,
publisher, doi, ``@type``) are not compared.

Correctability follows the table of section 3, with these refinements:

* a missing value is proposed (ADD) only for the fields BibTeX expects for the entry type
  (:data:`ADD_FIELDS`): an ``@article`` without ``publisher`` is not "missing" a publisher, so
  a registry that reports one does not turn ``VERIFIED`` into ``VERIFIED_WITH_CORRECTIONS``;
* a missing title, like a missing author list, is correctable;
* a DOI is added only from a record of the DOI's own registry (Crossref or DataCite), never a
  ``10.48550`` DOI for a published entry (section 14.3);
* an ``@type`` change is proposed for ``misc``/``unpublished``/``online`` entries only when the
  record's work kind maps to a BibTeX type (:data:`BIBTEX_TYPE`); a kind pair that fails
  ``kind.compatible@1`` is identity-relevant;
* a title that is the record's title once punctuation marks are deleted is correctable and
  proposed (``title.punctuation@1``); spaces next to punctuation are no difference;
* an entry read from typeset text is not charged with differences a line break explains
  (``verdict.reading_alternative@1``, rule A23), the series of a whole book is no venue
  (``verdict.book_series@1``, A24), and a repository's copy of an article is not linked to an
  entry that names a venue (``verdict.repository_copy@1``, A25);
* a value that may not be adopted (an all-upper-case registry title, section 14.4) is still a
  difference, but no ``FieldDiff`` carries it. If every difference is correctable and none can
  be represented, the verdict is ``VERIFIED`` and the trace records the withheld differences.

``FieldDiff.after`` holds the registry value as reported (markup removed, retraction stamps
stripped); LaTeX encoding and brace protection are applied by the corrections planner.

**Retraction** (section 15) is computed for the subject of section 15.1: the best candidate's work
cluster for ``VERIFIED``, ``VERIFIED_WITH_CORRECTIONS`` and ``METADATA_MISMATCH``, and the
suggested target of ``ID_POINTS_ELSEWHERE``. Every other verdict leaves it ``not_checked``: the
cited work is not known.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Final, Protocol

from anyascii import anyascii
from rapidfuzz.distance import Levenshtein

from citeproof.config.models import MatchingConfig, VerdictConfig
from citeproof.core.matching.comparators import (
    UNCERTAIN,
    FamilyKeys,
    WorkView,
    compare_authors,
    compare_identifier,
    compare_pages,
    compare_venue,
    compare_year,
    entry_view,
    families_compatible,
    families_may_agree,
    family_overlap,
    identifier_key,
    names_comparable_views,
    record_view,
    swapped_name_view,
    text_script,
    title_similarity,
    titles_comparable,
    unsplit_name_view,
    year_gap,
)
from citeproof.core.matching.constraints import (
    STRICT_YEAR_KINDS,
    kinds_compatible,
    locators_conflict,
    title_contained,
    title_numbers_differ,
    version_class,
    version_classes_compatible,
)
from citeproof.core.matching.queries import AGGREGATOR_PROVIDERS, RECORD_REGISTRIES
from citeproof.core.matching.resolver import (
    VERSION_RELATION_TYPES,
    CandidateAssessment,
    Resolution,
    candidate_sort_key,
    is_merged_work,
)
from citeproof.core.normalize.identifiers import ARXIV_DOI_PREFIX
from citeproof.core.normalize.names import fold_name
from citeproof.core.normalize.pages import parse_pages
from citeproof.core.normalize.titles import (
    TitleSource,
    and_key,
    main_title,
    normalize_title,
    notice_kind,
    strip_markup,
    title_key,
)
from citeproof.core.normalize.venues import (
    SERIES_CONTAINER_FLAG,
    VenueIndex,
    is_entry_series,
    is_preprint_venue,
    venues_equivalent,
)
from citeproof.core.refparse.authors import PARTICLES
from citeproof.core.refparse.reasons import (
    IDENTITY_UNRELIABLE_REASONS,
    READING_ENTRY_REASONS,
    READING_UNRELIABLE_REASONS,
)
from citeproof.core.verdict import retraction as retraction_mod
from citeproof.core.verdict.crosscheck import (
    CROSS_CHECK_RULE,
    author_difference_unconfirmed,
    authors_near_in_order,
    container_start_irregular,
    irregular_venue_reading,
    part_numbers_differ,
    record_names_irregular,
    title_repeats_itself,
    titles_differ_only_in_form,
    venue_consistent,
    venue_place_tail,
)
from citeproof.core.verdict.signals import (
    TEXT_ELSEWHERE_RULE,
    EntryIdentifier,
    RaReading,
    SignalInputs,
    build_coverage,
    check_identifiers,
    entry_identifiers,
    extract_signals,
    required_reachable,
    strong_groups,
    text_elsewhere_unconfirmed,
)
from citeproof.model.correction import FieldDiff, lineage_of
from citeproof.model.enums import (
    PRINTED_SOURCE_FORMATS,
    Confidence,
    DiffBasis,
    DiffOp,
    IdentifierType,
    IndependenceGroup,
    MatchDecision,
    Outcome,
    ProviderRole,
    ReadTier,
    RecordSourceFormat,
    RetrievalMode,
    UnavailableReason,
    Verdict,
    WorkKind,
)
from citeproof.model.evidence import Evidence
from citeproof.model.fields import FieldValue
from citeproof.model.matching import Candidate, MatchResult, TraceStep
from citeproof.model.person import Person
from citeproof.model.provider import LookupResult, ProviderRecord
from citeproof.model.record import BibRecord
from citeproof.model.verdict import (
    ACCUSING_VERDICTS,
    ProviderCoverage,
    ProviderRelevanceTable,
    RetractionReport,
    Signal,
    VerdictThresholds,
    VerificationResult,
    reachable_search_providers,
)

__all__ = [
    "ADD_FIELDS",
    "AGGREGATOR_PROVIDERS",
    "AGGREGATOR_RULE",
    "BIBTEX_TYPE",
    "ENVELOPE_RULE",
    "LOCATORS_RULE",
    "NUMBERS_RULE",
    "POLICY_RULE",
    "RECORD_KIND_RULE",
    "RENDERED_RULE",
    "ROW8_RULE",
    "SHORT_VENUE_PROVIDERS",
    "TEXT_BASIS_FIELDS",
    "TEXT_BASIS_RULE",
    "TEXT_SEARCH_IDENTITY_RULE",
    "TEXT_VENUE_PART_RULE",
    "VERSION_DOI_RULE",
    "VERSION_UNKNOWN_RULE",
    "Difference",
    "VerdictInputs",
    "adopted_set",
    "authority_order",
    "decide",
    "field_differences",
    "identifier_conflict",
    "identity_fields_high",
    "is_hybrid",
    "merged_versions_unconfirmed",
    "other_version_doi",
    "text_basis_unreliable",
    "text_identity_unconfirmed",
    "venue_written_form",
    "version_conflict",
]

POLICY_RULE: Final = "verdict.table@1"
DIFF_RULE: Final = "verdict.correctable@1"
ROW8_RULE: Final = "verdict.identifier_record@1"
RENDERED_RULE: Final = "verdict.rendered_text@1"
NUMBERS_RULE: Final = "title.numbers@1"
LOCATORS_RULE: Final = "locator.conflict@1"
VERSION_UNKNOWN_RULE: Final = "verdict.version_unknown@1"
_UNPLACED_TYPES: Final = frozenset({"misc", "unpublished", "online", "electronic", "www"})
_PUBLISHED_KINDS: Final = frozenset(
    {WorkKind.JOURNAL_ARTICLE, WorkKind.PROCEEDINGS_ARTICLE, WorkKind.BOOK_CHAPTER}
)

#: Fields a missing value may be proposed for, per BibTeX entry type (required and the usual
#: optional fields of the standard styles). ``author``, ``title``, ``year`` and ``doi`` apply to
#: every type.
ADD_FIELDS: Final[Mapping[str, frozenset[str]]] = {
    "article": frozenset({"journal", "volume", "number", "pages"}),
    "inproceedings": frozenset({"booktitle", "pages"}),
    "conference": frozenset({"booktitle", "pages"}),
    "incollection": frozenset({"booktitle", "publisher", "pages"}),
    "inbook": frozenset({"booktitle", "publisher", "pages"}),
    "book": frozenset({"publisher"}),
}
_ADD_ALWAYS: Final = frozenset({"author", "title", "year", "doi"})

#: Work kind -> the BibTeX entry type proposed for a ``misc``/``unpublished``/``online`` entry.
BIBTEX_TYPE: Final[Mapping[WorkKind, str]] = {
    WorkKind.JOURNAL_ARTICLE: "article",
    WorkKind.PROCEEDINGS_ARTICLE: "inproceedings",
    WorkKind.BOOK_CHAPTER: "incollection",
    WorkKind.BOOK: "book",
    WorkKind.REPORT: "techreport",
}
_GENERIC_TYPES: Final = frozenset({"misc", "unpublished", "online"})
_WILDCARD_KINDS: Final = frozenset({WorkKind.OTHER, WorkKind.UNKNOWN})

_CROSSREF_ORDER: Final = ("crossref", "openalex", "dblp")
_DATACITE_ORDER: Final = ("datacite", "arxiv", "openalex", "dblp")
_NO_DOI_ORDER: Final = ("dblp", "openalex", "crossref", "datacite")
_DOI_REGISTRIES: Final = frozenset({"crossref", "datacite"})
#: Providers whose container title is a short venue name, never a value to propose.
SHORT_VENUE_PROVIDERS: Final = frozenset({"dblp"})
#: Aggregators: their records gather the registries' data and copies held by repositories
#: (OpenAlex's primary location may be a repository, its year the year of a deposit). A value
#: only an aggregator holds is never proposed, and a difference only an aggregator shows is not
#: an accusation (``verdict.aggregator_values@1``).
AGGREGATOR_RULE: Final = "verdict.aggregator_values@1"
#: A TeX display formula in a registry title: the deposit kept the formula next to its plain
#: rendering, so the title is not a value to adopt.
TITLE_MATH_MARK: Final = "$$"
#: Flag of an OpenAlex record whose container title is an e-book platform's name ("Springer
#: eBooks"): a catalogue, never the venue (the provider sets it, ``openalex.repository_location@1``).
PLATFORM_VENUE_FLAG: Final = "openalex.platform_venue"
_RETRACTION_VERDICTS: Final = frozenset(
    {Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS, Verdict.METADATA_MISMATCH}
)


# -- inputs ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VerdictInputs:
    """One entry and everything recorded about it.

    * ``resolution``: :func:`~citeproof.core.matching.resolver.resolve` of the entry against
      ``candidates`` (the same candidates);
    * ``lookups``: every provider call for the entry in plan order, refused calls included
      (``privacy_blocked``, ``disabled``, ...), and the retraction lookups (Retraction Watch,
      ...);
    * ``ra``: doi.org/ra's answer for each of the entry's DOI readings;
    * ``evidence``: evidence id -> :class:`Evidence` for those calls (the documented
      ``not_found_rule`` lives there);
    * ``as_of_year``: the year of the run's ``as_of_date``;
    * ``roles``: roles of plugin providers (built-ins have fixed roles);
    * ``venue_index``: the packaged venue abbreviation index used by the resolver."""

    record: BibRecord
    work_kind: WorkKind
    resolution: Resolution
    candidates: tuple[Candidate, ...]
    lookups: tuple[LookupResult, ...]
    ra: tuple[RaReading, ...] = ()
    evidence: Mapping[str, Evidence] = field(default_factory=dict)
    as_of_year: int | None = None
    roles: Mapping[str, ProviderRole] = field(default_factory=dict)
    entry: WorkView | None = None
    venue_index: VenueIndex | None = None


# -- identifier conflict (row 2) -------------------------------------------------------------


def _identifier_groups(identifiers: Sequence[EntryIdentifier]) -> dict[str, int]:
    """Clustering key of every reading -> index of the entry identifier it belongs to."""
    out: dict[str, int] = {}
    for i, ident in enumerate(identifiers):
        for reading in ident.readings:
            out.setdefault(identifier_key(ident.type, reading), i)
    return out


def _cannot_link(a: WorkView, b: WorkView, cfg: MatchingConfig) -> str | None:
    best = title_similarity(a, b)
    if best is not None and best[0] < cfg.title_floor:
        return f"title.floor@1 false (score={best[0]:.6f})"
    gap = year_gap(a, b)
    if (
        gap is not None
        and gap > cfg.year_tolerance
        and (a.work_kind in STRICT_YEAR_KINDS or b.work_kind in STRICT_YEAR_KINDS)
    ):
        return f"year.tolerance@1 false (distance={gap})"
    if (
        a.author_families
        and b.author_families
        and family_overlap(a.author_families, b.author_families, families_may_agree) == 0
    ):
        return "no shared author family"
    return None


def identifier_conflict(
    identifiers: Sequence[EntryIdentifier],
    resolution: Resolution,
    candidates: Mapping[str, Candidate],
    cfg: MatchingConfig,
) -> tuple[str, str, str] | None:
    """Row 2: ``(candidate a, candidate b, reason)`` for the first pair (in candidate order) of
    id candidates of two different entry identifiers whose records cannot-link, else ``None``."""
    groups = _identifier_groups(identifiers)
    ids: list[tuple[CandidateAssessment, int]] = []
    for a in resolution.assessments:
        cand = candidates.get(a.result.candidate_id)
        if cand is None or not a.id_candidate or cand.query.identifier is None:
            continue
        q = cand.query.identifier
        group = groups.get(identifier_key(q.type, q.value))
        if group is not None:
            ids.append((a, group))
    for i, (a, ga) in enumerate(ids):
        for b, gb in ids[i + 1 :]:
            if ga == gb:
                continue
            ca, cb = a.result.work_cluster_id, b.result.work_cluster_id
            if ca == cb or resolution.version_related(ca, cb):
                continue
            why = _cannot_link(
                record_view(candidates[a.result.candidate_id].provider_record),
                record_view(candidates[b.result.candidate_id].provider_record),
                cfg,
            )
            if why is not None:
                return a.result.candidate_id, b.result.candidate_id, why
    return None


def is_hybrid(signals: Iterable[Signal]) -> bool:
    return any(s.independence_group is IndependenceGroup.HYBRID for s in signals)


# -- adopted set and differences (section 3, 14.1) -------------------------------------------


def _venue_unconfirmed(
    record: BibRecord, members: Sequence[Candidate], found: Sequence[Difference], resolution: Resolution
) -> bool:
    """``verdict.venue_unconfirmed@1`` for a MATCH without identity differences: the entry
    prints a venue, no venue difference was found (a DBLP short name is never proposed), the
    venue comparison of every record of the matched work is ``diff`` (none is ``same`` or
    ``near``: the venue index did not recognise one as a form of the other), and the venue of
    every such record that has one clearly differs from the entry's."""
    if any(d.field in ("journal", "journaltitle", "booktitle") for d in found) or _whole_book(members):
        return False
    ids = {c.candidate_id for c in members}
    levels = [
        c.level
        for a in resolution.assessments
        if a.result.candidate_id in ids
        for c in a.result.comparisons
        if c.field == "venue" and c.level != "missing"
    ]
    if not levels or any(level != "diff" for level in levels):
        return False
    vfield = _venue_field(record)
    raw = _entry_raw(record, vfield) if vfield is not None else None
    if not raw:
        return False
    series = _entry_raw(record, "series")
    if any(SERIES_CONTAINER_FLAG in c.provider_record.flags for c in members):
        return False  # a series volume's title: no venue claim
    if vfield is not None and _venue_is_publisher(record, vfield, members):
        return False  # the publisher printed where the venue stands (verdict.publisher_as_venue@1)
    venues = [v for c in members if (v := _container(c.provider_record))]
    if any(is_entry_series(series, v) for v in venues):
        return False  # the record names the entry's own series (verdict.book_series@1)
    return bool(venues) and all(venues_clearly_differ(raw, v) for v in venues)


def adopted_set(
    best: CandidateAssessment, resolution: Resolution, candidates: Mapping[str, Candidate]
) -> tuple[Candidate, ...]:
    """The best candidate and every same-cluster candidate that is a MATCH or an id candidate
    that is not a NON_MATCH, in authority order (section 14.1). An identifier record that is a
    NON_MATCH (another work an aggregator filed under the same DOI) never supplies a value.

    ``verdict.same_version_values@1``: a cluster can hold the preprint and the published
    version of one work; only records of the best candidate's version class (preprint,
    published, or unknown) supply values, so a correction never imports the DOI, venue or
    pages of the other version."""
    cluster = best.result.work_cluster_id
    best_class = version_class(best.work_kind)
    members = [
        candidates[a.result.candidate_id]
        for a in resolution.assessments
        if a.result.candidate_id in candidates
        and (
            a.result.candidate_id == best.result.candidate_id
            or (
                a.result.work_cluster_id == cluster
                and version_class(a.work_kind) == best_class
                and (
                    a.result.decision is MatchDecision.MATCH
                    or (a.id_candidate and a.result.decision is not MatchDecision.NON_MATCH)
                )
            )
        )
    ]
    order = authority_order(members)
    weight = {a.result.candidate_id: a.result for a in resolution.assessments}
    rank = {p: i for i, p in enumerate(order)}
    return tuple(
        sorted(
            members,
            key=lambda c: (
                rank.get(c.provider_record.provider, len(order)),
                c.provider_record.provider,
                *candidate_sort_key(weight[c.candidate_id]),
            ),
        )
    )


def authority_order(members: Sequence[Candidate]) -> tuple[str, ...]:
    """Section 14.1: the provider authority order of a cluster."""
    providers = {c.provider_record.provider for c in members}
    if "crossref" in providers:
        return _CROSSREF_ORDER
    if providers & {"datacite", "arxiv"}:
        return _DATACITE_ORDER
    return _NO_DOI_ORDER


@dataclass(frozen=True, slots=True)
class Difference:
    """One difference between the entry and the adopted record.

    ``after`` is ``None`` when the value may not be adopted (section 14.4); such a difference
    still counts but yields no :class:`FieldDiff`. ``not_a_defect`` names why a difference
    found between the extracted fields and the record is not a defect of the reference (it is
    then neither counted nor proposed, only traced). ``aggregator_only`` marks a value that
    only an aggregator record holds (``verdict.aggregator_values@1``): it is never proposed, and
    an identity-relevant difference of that kind is no accusation."""

    field: str
    op: DiffOp
    correctable: bool
    before: str | None
    after: str | None
    source: Candidate
    agreeing: tuple[str, ...]
    detail: str
    not_a_defect: str | None = None
    aggregator_only: bool = False
    #: The record's value even when it may not be adopted (``after`` is then ``None``).
    record_value: str | None = None
    #: The rule that found the difference is no defect (default ``verdict.rendered_text@1``).
    defect_rule: str = RENDERED_RULE


def _entry_raw(record: BibRecord, name: str) -> str | None:
    fv = record.effective_fields().get(name)
    if fv is None:
        return None
    text = fv.raw if fv.raw is not None else fv.value
    return text if text is not None and text.strip() else None


def _norm(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


_LEADING_ZEROS: Final = re.compile(r"(?<![0-9])0+(?=[0-9])")


def _norm_number(text: str | None) -> str:
    """:func:`_norm` with the leading zeros of every digit run removed: volume ``04`` and issue
    ``01`` are volume 4 and issue 1 (``number.leading_zero@1``)."""
    return _LEADING_ZEROS.sub("", _norm(text))


def _all_upper(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and all(c.isupper() for c in letters) and len(letters) > 3


def _title_text(r: ProviderRecord) -> str | None:
    """The record's full title: its title and subtitle joined (``Title: Subtitle``). A title
    that already ends with the subtitle (some deposits repeat it there) is kept as it is, the
    same convention as the rule context's ``evidence.<provider>.title``."""
    if not r.title:
        return None
    text = normalize_title(r.title, TitleSource.MARKUP).search
    if r.subtitle:
        sub = normalize_title(r.subtitle, TitleSource.MARKUP).search
        if sub and not _norm(text).endswith(_norm(sub)):
            text = f"{text}: {sub}"
    return text or None


def _full_title_keys(members: Sequence[Candidate]) -> frozenset[str]:
    """Keys of the full titles (title plus subtitle) and alternate titles of the adopted set. A
    bare title without its subtitle is not among them: matching only the main title is the
    "missing subtitle" difference of section 3."""
    keys: set[str] = set()
    for c in members:
        r = c.provider_record
        text = _title_text(r)
        if text:
            keys.add(normalize_title(text, TitleSource.PLAIN).key)
        keys.update(normalize_title(t, TitleSource.MARKUP).key for t in r.alternate_titles)
    return frozenset(k for k in keys if k)


def _person_text(r: ProviderRecord) -> str | None:
    parts: list[str] = []
    for p in r.authors:
        if p.is_others:
            continue
        if p.literal is not None:
            parts.append("{" + p.literal + "}")
            continue
        family = " ".join(x for x in (p.von, p.family) if x)
        name = family
        if p.suffix:
            name = f"{name}, {p.suffix}"
        if p.given:
            name = f"{name}, {p.given}"
        parts.append(name)
    if not parts:
        return None
    if r.authors_truncated or any(p.is_others for p in r.authors):
        parts.append("others")
    return " and ".join(parts)


def _year_of(r: ProviderRecord) -> int | None:
    if r.issued is not None:
        return r.issued.year
    return r.year_set[0] if r.year_set else None


def _first(
    members: Sequence[Candidate], get: Callable[[ProviderRecord], str | None]
) -> tuple[Candidate, str] | None:
    for c in members:
        value = get(c.provider_record)
        if value is not None and value.strip():
            return c, value
    return None


def _is_aggregator(c: Candidate) -> bool:
    return c.provider_record.provider in AGGREGATOR_PROVIDERS


def _adopt(
    members: Sequence[Candidate], get: Callable[[ProviderRecord], str | None]
) -> tuple[Candidate, str, bool] | None:
    """``verdict.aggregator_values@1``: the adopted value of a field and whether only an
    aggregator holds it. A registry (or DBLP) value comes first, in authority order; an
    aggregator's value is returned only when no other record has one."""
    found = _first([c for c in members if not _is_aggregator(c)], get)
    if found is not None:
        return found[0], found[1], False
    found = _first(members, get)
    return None if found is None else (found[0], found[1], True)


def _agreeing(
    members: Sequence[Candidate], get: Callable[[ProviderRecord], str | None], value: str
) -> tuple[str, ...]:
    target = _norm(value)
    return tuple(
        sorted(
            {
                lineage_of(c.provider_record.provider)
                for c in members
                if _norm(get(c.provider_record)) == target
            }
        )
    )


_ENTITY_RE: Final = re.compile(
    r"&(?:[A-Za-z]{2,8}|#[0-9]{2,6}|#x[0-9A-Fa-f]{2,5});|&(?:amp|lt|gt|quot)(?![A-Za-z0-9;])"
)


def _entity_only(raw: str | None, keys: Iterable[str]) -> bool:
    """The entry title differs from the record's only by an HTML character entity written into
    it ("Hypothesis \\&amp; Verification"): a correctable typing defect, not another title."""
    if raw is None or _ENTITY_RE.search(raw) is None:
        return False
    decoded = normalize_title(html.unescape(raw), TitleSource.LATEX).key
    return bool(decoded) and decoded in set(keys)


TITLE_PUNCTUATION_RULE: Final = "title.punctuation@1"
#: Spaces next to a punctuation mark, and the dash forms a deposit may use for a hyphen.
_SPACE_AT_PUNCT: Final = re.compile(r"\s*([^\w\s])\s*")
_DASHES: Final = dict.fromkeys(map(ord, "\u2010\u2011\u2012"), "-")


def _spacing_form(text: str) -> str:
    folded = anyascii(" ".join(text.translate(_DASHES).casefold().split()))
    return _SPACE_AT_PUNCT.sub(r"\1", folded)


def _spacing_only(record: BibRecord, members: Sequence[Candidate], entry_key: str) -> bool:
    """``title.punctuation@1``: the entry title and a full title of the record are the same text
    once the spaces next to punctuation marks are dropped ("ent-6,7-seco-kaurane" and a deposit's
    "ent - 6,7 - seco - kaurane" with hyphen characters). That is no difference of the
    reference."""
    raw = _entry_raw(record, "title")
    if raw is None or not entry_key:
        return False
    mine = _spacing_form(normalize_title(raw, TitleSource.LATEX).decoded)
    for c in members:
        text = _title_text(c.provider_record)
        if text and _spacing_form(normalize_title(text, TitleSource.PLAIN).decoded) == mine:
            return True
    return False


def _letters_form(text: str) -> str:
    """Words of ``text`` with every character that is not a letter, digit or space deleted."""
    folded = anyascii(text.translate(_DASHES)).casefold()
    return " ".join("".join(ch for ch in folded if ch.isalnum() or ch.isspace()).split())


def _punctuation_only(record: BibRecord, members: Sequence[Candidate]) -> bool:
    """``title.punctuation@1``: the entry title and a full title of the record are the same
    words once punctuation marks are deleted ("SU4" for "SU(4)", "Maz'ya" for "Mazya",
    "waste-water" for "wastewater"): a correctable difference of the same title (section 3).
    Words run together or split apart ("ofent" for "of ent") are not punctuation."""
    raw = _entry_raw(record, "title")
    if raw is None:
        return False
    mine = _letters_form(normalize_title(raw, TitleSource.LATEX).decoded)
    if len(mine.replace(" ", "")) < ARTEFACT_MIN_CHARS:
        return False
    for c in members:
        text = _title_text(c.provider_record)
        if text and _letters_form(normalize_title(text, TitleSource.PLAIN).decoded) == mine:
            return True
    return False


TITLE_SLIP_RULE: Final = "title.slip@1"
#: Most character edits (on the title keys) that ``title.slip@1`` treats as a typing slip.
TITLE_SLIP_MAX_EDITS: Final = 2
#: Shortest title key (characters) ``title.slip@1`` applies to: in a short title one letter
#: may be the whole difference between two works.
TITLE_SLIP_MIN_CHARS: Final = 20


def _slip_only(entry: WorkView, views: Sequence[WorkView], members: Sequence[Candidate]) -> bool:
    """``title.slip@1``: the entry title and a full title of the record differ by at most
    :data:`TITLE_SLIP_MAX_EDITS` characters ("Germany" for "German", "Choosen" for "Chosen"),
    while every author family name and the year agree and the record is the cited version by
    its identifier or its venue: a typing slip on one side or the other, which side is not
    known. The difference is correctable, never identity-relevant, and the corrected list only
    reports it (``report.reflist_exports``). Without an identifier or a venue to tie them, one
    letter may be the difference between a preprint's title and its published version's
    (``verdict.version_unknown@1``)."""
    if not entry.title_keys or len(entry.title_keys[0]) < TITLE_SLIP_MIN_CHARS:
        return False
    if not any(
        compare_authors(entry, v)[0] == "all_family"
        and compare_year(entry, v)[0] == "exact"
        and (compare_identifier(entry, v)[0] == "same" or compare_venue(entry, v)[0] == "same")
        for v in views
    ):
        return False
    mine = entry.title_keys[0]
    return any(
        Levenshtein.distance(mine, key, score_cutoff=TITLE_SLIP_MAX_EDITS) <= TITLE_SLIP_MAX_EDITS
        for key in _full_title_keys(members)
    )


BOOK_AUTHOR_ORDER_RULE: Final = "verdict.book_author_order@1"


def _same_persons_reordered(entry: WorkView, view: WorkView) -> bool:
    """The two author lists name the same persons in another order."""
    fa, fb = entry.author_families, view.author_families
    return bool(fa) and len(fa) == len(fb) and family_overlap(fa, fb) == len(fa)


def _book_order_unconfirmed(entry: WorkView, members: Sequence[Candidate], views: Sequence[WorkView]) -> bool:
    """``verdict.book_author_order@1``: a book whose record lists the entry's authors in another
    order is no author difference unless two independent sources (not aggregators) give that
    order and none gives the entry's. Editions and printings of a book order their authors
    differently, and registries copy one of them (the first edition of "The Elements of
    Statistical Learning" is "Hastie, Friedman, Tibshirani" in DBLP and "Hastie, Tibshirani,
    Friedman" on the title page)."""
    if not any(c.provider_record.work_kind in _WHOLE_BOOK_KINDS for c in members):
        return False
    with_authors = [(c, v) for c, v in zip(members, views, strict=True) if v.author_families]
    if not with_authors or not all(_same_persons_reordered(entry, v) for _, v in with_authors):
        return False
    agreeing = {c.provider_record.provider for c, _ in with_authors if not _is_aggregator(c)}
    return len(agreeing) < 2


def field_differences(
    record: BibRecord,
    entry: WorkView,
    members: Sequence[Candidate],
    cfg: MatchingConfig,
    venue_index: VenueIndex | None = None,
) -> tuple[Difference, ...]:
    """Every difference between the entry and the adopted set ``members`` (section 3), sorted
    by field."""
    if not members:
        return ()
    best_view = record_view(members[0].provider_record)
    views = [record_view(c.provider_record) for c in members]
    same_version = version_classes_compatible(
        version_class(entry.work_kind), version_class(best_view.work_kind)
    )
    may_add = _ADD_ALWAYS | ADD_FIELDS.get(record.entry_type, frozenset())
    out: list[Difference] = []

    def add(
        name: str,
        op: DiffOp,
        correctable: bool,
        before: str | None,
        source: Candidate,
        after: str | None,
        get: Callable[[ProviderRecord], str | None],
        detail: str,
        aggregator_only: bool = False,
    ) -> None:
        agreeing = _agreeing(members, get, after) if after is not None else ()
        out.append(
            Difference(
                name,
                op,
                correctable,
                before,
                after,
                source,
                agreeing,
                detail,
                aggregator_only=aggregator_only,
                record_value=get(source.provider_record),
            )
        )

    # title
    adopted_title = _adopt(members, _title_text)
    if adopted_title is not None:
        src, text, agg = adopted_title
        # a title in capitals, or one carrying a TeX display formula next to its plain rendering
        # ("$$...$$ τ ⟶ 3 μ", a deposit that kept both), is not a value to adopt
        math = TITLE_MATH_MARK in text
        shown = None if _all_upper(text) or math else text
        if not entry.title_keys:
            if "title" in may_add:
                add("title", DiffOp.ADD, True, None, src, shown, _title_text, "title missing", agg)
        elif (
            and_key(entry.title_keys[0]) not in {and_key(k) for k in _full_title_keys(members)}
            and not _spacing_only(record, members, entry.title_keys[0])
            and any(titles_comparable(entry, v) for v in views if v.title_keys)
        ):
            main_key = normalize_title(main_title(text), TitleSource.PLAIN).key
            rest = text.split(":", 1)[1] if ":" in text else ""
            sub_tokens = normalize_title(rest, TitleSource.PLAIN).key.split() if rest else []
            subtitle_only = (
                main_key == entry.title_keys[0] and len(sub_tokens) >= 1 and len(main_key.split()) >= 4
            ) or (record.entry_text is not None and _printed_part_of_title(text, entry.title_keys[0]))
            entity_only = _entity_only(_entry_raw(record, "title"), _full_title_keys(members))
            punctuation_only = _punctuation_only(record, members)
            slip_only = not (subtitle_only or entity_only or math or punctuation_only) and _slip_only(
                entry, views, members
            )
            add(
                "title",
                DiffOp.CHANGE,
                subtitle_only or entity_only or math or punctuation_only or slip_only,
                _entry_raw(record, "title"),
                src,
                shown,
                _title_text,
                "subtitle missing"
                if subtitle_only
                else (
                    "character entity"
                    if entity_only
                    else (
                        "record title has a display formula"
                        if math
                        else (
                            "punctuation differs"
                            if punctuation_only
                            else ("title differs by a slip" if slip_only else "title differs")
                        )
                    )
                ),
                agg,
            )

    # author
    complete = [c for c in members if not c.provider_record.authors_truncated]
    adopted_authors = _adopt(complete, _person_text)
    if adopted_authors is None or adopted_authors[2]:
        # a registry's truncated list comes before an aggregator's complete one
        registry = _first([c for c in members if not _is_aggregator(c)], _person_text)
        if registry is not None:
            adopted_authors = (registry[0], registry[1], False)
        elif adopted_authors is None:
            adopted_authors = _adopt(members, _person_text)
    if adopted_authors is not None:
        src, text, agg = adopted_authors
        if not entry.author_families:
            if _entry_raw(record, "author") is None and not _families_printed(record, src.provider_record):
                add("author", DiffOp.ADD, True, None, src, text, _person_text, "author missing", agg)
        # ``uncertain``: a group's name against its members (authors.corporate_vs_persons@1)
        # is no difference to correct
        elif (
            not any(
                compare_authors(entry, v)[0] in ("all_family", UNCERTAIN) for v in views if v.author_families
            )
            and not _book_order_unconfirmed(entry, members, views)
            and not _text_unsplit_names_agree(record, entry, members)
            and not any(
                compare_authors(entry, swapped_name_view(entry, c.provider_record))[0] == "all_family"
                for c in members
                if c.provider_record.authors
            )
            and not any(_authors_not_different(entry, v) for v in views if v.author_families)
        ):
            add(
                "author",
                DiffOp.CHANGE,
                False,
                _entry_raw(record, "author"),
                src,
                text,
                _person_text,
                "the same family names in another order"
                if any(_same_persons_reordered(entry, v) for v in views if v.author_families)
                else "family names differ",
                agg,
            )

    # year
    def year_text(r: ProviderRecord) -> str | None:
        y = _year_of(r)
        return None if y is None else str(y)

    adopted_year = _adopt(members, year_text)
    if adopted_year is not None:
        src, text, agg = adopted_year
        field_name = (
            "year" if _entry_raw(record, "year") is not None or _entry_raw(record, "date") is None else "date"
        )
        if not entry.years:
            if _entry_raw(record, "year") is None and _entry_raw(record, "date") is None:
                add("year", DiffOp.ADD, True, None, src, text, year_text, "year missing", agg)
        else:
            gaps = [g for v in views if (g := year_gap(entry, v)) is not None]
            if gaps and min(gaps) > 0:
                gap = min(gaps)
                add(
                    field_name,
                    DiffOp.CHANGE,
                    gap <= cfg.year_tolerance,
                    _entry_raw(record, field_name),
                    src,
                    text,
                    year_text,
                    f"year distance {gap}",
                    agg,
                )

    if same_version:
        _version_specific(record, entry, members, views, may_add, add, venue_index)
    if record.source_format in RENDERED_FORMATS:
        out = [_rendered_check(record, d) for d in out]
    return tuple(sorted(out, key=lambda d: (d.field, d.op.value)))


#: Formats whose entry fields are recovered from typeset text (a ``thebibliography`` item or a
#: PDF reference): the entry type is inferred and a field may be mis-split.
RENDERED_FORMATS: Final = frozenset(
    {
        RecordSourceFormat.BBL_BIBITEM,
        RecordSourceFormat.LATEX_THEBIBLIOGRAPHY,
        RecordSourceFormat.PDF_REFERENCE,
        RecordSourceFormat.TEXT_REFERENCE,
    }
)
#: Shortest value (letters and digits) whose presence in the reference text is trusted.
ARTEFACT_MIN_CHARS: Final = 8
_NO_TEXT_CHECK: Final = frozenset({"year", "volume", "number", "issue", "@type"})


def _fold(text: str, source: TitleSource) -> str:
    key = normalize_title(text, source).key
    return " ".join("".join(ch if ch.isalnum() else " " for ch in anyascii(key).casefold()).split())


def _find(haystack: str, needle: str, start: int = 0) -> int:
    """Token-bounded position of ``needle`` in ``haystack`` at or after ``start``, or -1."""
    if not needle:
        return -1
    pos = f" {haystack} ".find(f" {needle} ", start)
    return pos


def _names_in_order(text: str, families: Sequence[str]) -> bool:
    """Every family name occurs in ``text`` after the previous one. A name may also be matched
    with the spaces removed when it has at least six letters (a LaTeX accent splits a name in
    the reference text: ``Azreg-A{\\"\\i}nou``)."""
    padded = f" {text} "
    compact = text.replace(" ", "")
    pos = 0
    cpos = 0
    for fam in families:
        found = padded.find(f" {fam} ", pos)
        if found >= 0:
            pos = found + len(fam) + 1
            cpos = len(padded[:pos].replace(" ", ""))
            continue
        key = fam.replace(" ", "")
        if len(key) < 6:
            return False
        cfound = compact.find(key, cpos)
        if cfound < 0:
            return False
        cpos = cfound + len(key)
        # move the token position past the compact match
        seen = 0
        for i, ch in enumerate(padded):
            if ch != " ":
                seen += 1
            if seen >= cpos:
                pos = i + 1
                break
    return True


#: The ``\\bibitem[label]{key}`` head of a typeset item, or the printed label (``[12]``,
#: ``[Karan and Becerikli, 2005]``) of a PDF reference: neither is part of the reference text.
_ITEM_HEAD: Final = re.compile(r"^\s*(?:\\bibitem\s*(?:\[(?:[^\[\]]|\[[^\]]*\])*\])?\s*\{[^}]*\}|\[[^\]]*\])")


def _reference_body(raw: str) -> str:
    return _ITEM_HEAD.sub("", raw, count=1)


def _inferred_generic(record: BibRecord, kind: WorkKind) -> str | None:
    """The BibTeX type of ``kind`` when ``record`` was read from typeset text, its inferred type
    is generic and ``kind`` is a work printed with a container, else ``None``."""
    if record.source_format not in RENDERED_FORMATS or record.entry_type not in _GENERIC_TYPES:
        return None
    mapped = BIBTEX_TYPE.get(kind)
    return mapped if mapped in ("article", "inproceedings", "incollection") else None


PUBLISHER_VENUE_RULE: Final = "verdict.publisher_as_venue@1"


def _families_printed(record: BibRecord, r: ProviderRecord) -> bool:
    """A pasted reference (``TEXT_REFERENCE``) whose text holds every family name of the record
    ``r``: its authors are printed, only not read ("Gomes R. Title." read as one title), so
    they are not "missing"."""
    if record.source_format is not RecordSourceFormat.TEXT_REFERENCE:
        return False
    families = [p.family for p in r.authors if not p.is_others and p.family]
    if not families:
        return False
    text = _fold(_reference_body(record.raw_text), TitleSource.PLAIN)
    return all(_find(text, _fold(f, TitleSource.PLAIN)) >= 0 for f in families)


_ROMAN_NUMERAL_RE: Final = re.compile(r"(?i)M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
_ROMAN_VALUES: Final = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def _roman_or_number(value: str | None) -> int | None:
    """A volume or issue as a number: digits (leading zeros ignored) or one well-formed Roman
    numeral in any case; ``None`` for anything else."""
    text = (value or "").strip()
    if text.isdigit():
        return int(text)
    if not text or not _ROMAN_NUMERAL_RE.fullmatch(text):
        return None
    total, prev = 0, 0
    for ch in reversed(text.casefold()):
        n = _ROMAN_VALUES[ch]
        total = total - n if n < prev else total + n
        prev = max(prev, n)
    return total


TEXT_VERSION_SEARCH_RULE: Final = "verdict.text_version_search@1"
TEXT_MERGED_RULE: Final = "verdict.text_merged@2"
TEXT_SUBTITLE_RULE: Final = "verdict.text_subtitle@1"
TEXT_OTHER_PART_RULE: Final = "verdict.text_other_part@1"
#: Fewest words of a record title that :func:`_text_merged` looks for, printed exactly, in the
#: reference text when no title was read.
TEXT_MERGED_MIN_WORDS: Final = 4
#: Share of a record title's content words that must be printed together outside the read title.
TEXT_MERGED_OVERLAP: Final = 0.8
#: Words that carry no title content (they never count for or against an overlap).
_TITLE_STOPWORDS: Final = frozenset(
    {"a", "an", "the", "of", "in", "on", "for", "and", "to", "with", "at", "by", "from", "as", "or"}
)
#: Words of a trailing note between the locator and an identifier that do not open another work
#: (``Epub 2019 Jan 3.``, ``Available from``, ``Retrieved March 2``, ``[PMID ...]``).
_TAIL_NOTE_WORDS: Final = frozenset(
    {"doi", "https", "http", "org", "dx", "www", "available", "from", "at", "online", "retrieved"}
    | {"epub", "ahead", "of", "print", "pmid", "pmcid", "pmc", "url", "accessed", "on", "link", "via"}
    | {"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"}
    | {"january", "february", "march", "april", "june", "july", "august", "september", "october"}
    | {"november", "december", "pp", "p", "art", "article", "no", "e", "suppl", "vol"}
)
_WEB_ADDRESS_RE: Final = re.compile(r"(?:https?://|www\.)\S*|\b[\w-]+(?:\.[\w-]+)+/\S*", re.IGNORECASE)
_LOCATOR_FIELDS: Final = ("journal", "booktitle", "volume", "number", "pages", "year", "publisher")


#: Where a record title holds more than one part (``Main: Part; Reply``, ``Main. A reply``,
#: ``Main -- a reply`` with an en or em dash, ``Main (Extended abstract)``).
_TITLE_PART_SEP_RE: Final = re.compile(r"\s*[:;]\s+|\.\s+|\s+[\u2013\u2014]\s+|\s+-{1,2}\s+|\s*[(\[]")
#: The part number of a title (``, part I``, ``. II``, ``Part 2``): a difference in it is
#: reported, never charged.
_PART_NUMBER_TAIL_RE: Final = re.compile(
    r"^[\s,.:;\u2013\u2014-]*(?:(?:part|pt|teil|vol|volume)\.?\s*)?(?:(?=[ivx])x{0,3}(?:ix|iv|v?i{0,3})|[0-9]{1,3})\.?\s*$",
    re.IGNORECASE,
)


def _printed_part_of_title(record_title: str, read_key: str) -> bool:
    """A pasted reference printed the record's title up to one of its inner parts and left the
    rest out (``Quiet rivers: Usually slow; seldom dry`` for a record title that goes on
    ``; A reply to commentaries``; likewise after ``. ``, a dash or before a bracketed note):
    four words or more, the rest a part of its own (``verdict.text_title_part@2``). A part
    number left out (``, part I``) is not such a part: it names another work of a series."""
    if len(read_key.split()) < 4:
        return False
    for m in _TITLE_PART_SEP_RE.finditer(record_title):
        if _PART_NUMBER_TAIL_RE.match(record_title[m.start() :]):
            continue
        if normalize_title(record_title[: m.start()], TitleSource.PLAIN).key == read_key:
            return True
    return False


def _titles_differ_in_part_number(printed: str | None, registry: str | None) -> bool:
    """One title is the other followed by a part number (``Rivers, part I`` against
    ``Rivers``): the difference is reported, never charged (``verdict.text_title_part@2``)."""
    if not printed or not registry:
        return False
    a = normalize_title(printed, TitleSource.PLAIN).key
    b = normalize_title(registry, TitleSource.PLAIN).key
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if not short or not long_.startswith(short) or short == long_:
        return False
    return bool(_PART_NUMBER_TAIL_RE.match(long_[len(short) :]))


def _content_words(text: str) -> list[str]:
    """The folded words of ``text`` without :data:`_TITLE_STOPWORDS` (``&`` and ``and`` alike:
    ``normalize.title_and@1``)."""
    return [w for w in _fold(text, TitleSource.PLAIN).split() if w not in _TITLE_STOPWORDS]


def _title_printed_in(body: list[str], title: str) -> bool:
    """``title`` (or its main title before a ``:``, a subtitle left out) is printed in the
    folded words ``body``: at least :data:`TEXT_MERGED_OVERLAP` of its content words (and at
    least two) inside one window a few words longer than the title (one misspelt word, an
    ``&`` for ``and``)."""
    parts = [title]
    main = re.split(r"\s*[:.?!]\s+|\s+[\u2013\u2014-]\s+", title, maxsplit=1)[0]
    if main != title:
        parts.append(main)
    for part in parts:
        words = list(dict.fromkeys(_content_words(part)))
        if len(words) < 2:
            continue
        need = max(2, -(-len(words) * 8 // 10))
        width = len(words) + 4
        wanted = set(words)
        for i in range(max(1, len(body) - width + 1)):
            if len(wanted.intersection(body[i : i + width])) >= need:
                return True
    return False


def _same_title(read: str, record_title: str) -> bool:
    """The read title and a record title share most of their content words (half of the
    record's): the record is the work read, not another one."""
    rec = set(_content_words(record_title))
    if not rec:
        return True
    return len(rec.intersection(_content_words(read))) * 2 >= len(rec)


def _doi_after_unassigned(record: BibRecord) -> bool:
    """The reference's DOI follows two or more words that no field was read from, after the
    last venue, locator or year field (``... 12 (3): 145-167. Limpet Heat Tolerance. 2021. ...
    https://doi.org/...``): the identifier may belong to a second reference run on."""
    text = record.entry_text or ""
    doi = record.fields.get("doi")
    if doi is None or doi.text_span is None:
        return False
    start = doi.text_span[0]
    ends = [
        f.text_span[1]
        for name, f in record.fields.items()
        if name != "doi" and f.text_span is not None and f.text_span[1] <= start
    ]
    if not ends or not any(
        record.fields[n].text_span is not None and record.fields[n].text_span[1] <= start  # type: ignore[index]
        for n in _LOCATOR_FIELDS
        if n in record.fields
    ):
        return False
    # a web address in front of the identifier (a publisher page ending in ``/doi/``) is
    # the link the DOI is printed in, not words of a second reference
    gap = _WEB_ADDRESS_RE.sub(" ", text[max(ends) : start])
    words = [w for w in re.findall(r"[^\W\d_]{2,}", gap.casefold()) if w not in _TAIL_NOTE_WORDS]
    return len(words) >= 2


def _text_merged(
    record: BibRecord, resolution: Resolution, candidates: Mapping[str, Candidate]
) -> str | None:
    """``verdict.text_merged@2``: a pasted reference (``TEXT_REFERENCE``) whose own identifier
    resolves to another work than the one read, while the text shows a second reference run on:

    * the record's title is printed in the reference text outside the span read as its title
      (:func:`_title_printed_in`: most of its content words together, a subtitle left out, one
      misspelt word, ``&`` for ``and``; any length of two content words or more), or
    * the identifier follows two or more words read as no field after the locator
      (:func:`_doi_after_unassigned`).

    The record "is another work" when its title shares less than half of its content words
    with the title read (:func:`_same_title`). With no title read, the first test asks for the
    record's whole title of :data:`TEXT_MERGED_MIN_WORDS` words or more printed exactly (rule
    version 1). Two references may then have run together, the second one opening with its
    title (no author head), and the identifier may be the second one's. ``None`` when the rule
    does not apply, else the reason."""
    if record.source_format is not RecordSourceFormat.TEXT_REFERENCE or not record.entry_text:
        return None
    text = record.entry_text
    title = record.fields.get("title")
    read_title = str(title.value) if title is not None and title.value else ""
    if title is not None and title.text_span is not None:
        start, end = title.text_span
        text = text[:start] + " " + text[end:]
    body = _fold(text, TitleSource.PLAIN)
    words = body.split()
    for a in resolution.assessments:
        if not a.id_candidate:
            continue
        c = candidates.get(a.result.candidate_id)
        if c is None or not c.provider_record.title:
            continue
        rec_title = c.provider_record.title
        key = _fold(rec_title, TitleSource.PLAIN)
        if not read_title:
            if len(key.split()) >= TEXT_MERGED_MIN_WORDS and _find(body, key) >= 0:
                return f"{a.result.candidate_id}: its title is printed outside the reference's title"
            continue
        if _same_title(read_title, rec_title):
            continue
        if _title_printed_in(words, rec_title):
            return f"{a.result.candidate_id}: its title is printed outside the reference's title"
        if _doi_after_unassigned(record):
            return f"{a.result.candidate_id}: the identifier follows text read as no field"
    return None


DOI_ALIAS_RULE: Final = "verdict.doi_alias@1"


def _doi_alias(entry: WorkView, members: Sequence[Candidate]) -> bool:
    """``verdict.doi_alias@1``: a DOI registry (Crossref, DataCite) answered the lookup of the
    reference's own DOI with a record that carries another DOI (an alias or a redirect to the
    primary DOI): the printed DOI names this work, so the two DOIs are no difference. An
    aggregator's answer never counts: it merges versions (a preprint DOI answered with the
    published work)."""
    printed = {d.casefold() for d in entry.dois}
    for c in members:
        q = c.query.identifier
        if (
            c.provider_record.provider in _DOI_REGISTRIES
            and c.retrieval is RetrievalMode.IDENTIFIER_LOOKUP
            and q is not None
            and q.type is IdentifierType.DOI
            and q.value.casefold() in printed
        ):
            return True
    return False


def _venue_is_publisher(record: BibRecord, vfield: str, members: Sequence[Candidate]) -> bool:
    """``verdict.publisher_as_venue@1``: a pasted reference (``TEXT_REFERENCE``) whose venue
    names the publisher of the matched work ("Title. Northfield Press; 2018. p. 1-18.", a
    chapter or a reference entry printed without its book): the name stands where a style
    prints the publisher, so it is no venue difference. Other inputs are unchanged."""
    if record.source_format is not RecordSourceFormat.TEXT_REFERENCE:
        return False
    printed = _entry_raw(record, vfield)
    if not printed:
        return False
    key = _fold(printed, TitleSource.PLAIN)
    if not key:
        return False
    return any(
        m.provider_record.publisher and _fold(m.provider_record.publisher, TitleSource.PLAIN) == key
        for m in members
    )


def _rendered_check(record: BibRecord, d: Difference) -> Difference:
    """``verdict.rendered_text@1``: for an entry recovered from typeset text, a difference is not a
    defect of the reference when (a) it is the entry type (inferred, never written by the
    author), or (b) the record's value is already in the reference text (the extractor split
    the reference wrongly). The reference text is the record's ``raw_text`` without the item
    head. For the author list, (b) needs every family name of the record in order, every given
    name, its initial or its initials run together ("LO" for "Lars O."), and no more extracted
    persons than the record has (a printed list with an extra name is a real difference); when
    no author was extracted from a list printed with "et al.", the first
    :data:`ET_AL_MIN_NAMES` family names in order suffice. A value
    shorter than :data:`ARTEFACT_MIN_CHARS` that has a letter counts as printed when the
    reference text holds it more often than the extracted fields do (``IEEE`` printed as the
    publisher after ``2022 IEEE Sensors``).

    ``verdict.reading_alternative@1`` (:func:`_reading_check`) then drops differences that a
    line break of the typeset text explains."""
    if d.field == "@type":
        return replace(d, not_a_defect="entry type inferred from typeset text")
    if d.field in _NO_TEXT_CHECK:
        return d
    if d.after is None:
        return _reading_check(record, d) or d
    source = TitleSource.PLAIN if record.source_format in PRINTED_SOURCE_FORMATS else TitleSource.LATEX
    text = _fold(_reference_body(record.raw_text), source)
    if d.field == "author":
        persons = [p for p in d.source.provider_record.authors if not p.is_others and p.family]
        families = [_fold(" ".join(x for x in (p.von, p.family) if x), TitleSource.MARKUP) for p in persons]
        tokens = set(text.split())
        extracted = len([p for p in record.authors if not p.is_others])
        shown = persons
        if (
            extracted == 0
            and not _names_in_order(text, families)
            and len(families) > ET_AL_MIN_NAMES
            and _find(text, "et al") >= 0
            and _names_in_order(text, families[:ET_AL_MIN_NAMES])
        ):
            # the extractor found no author in a list printed as "White, Ising, von Klitzing, ...
            # et al.": the names before "et al." are the record's first names, in order
            shown = persons[:ET_AL_MIN_NAMES]
            families = families[:ET_AL_MIN_NAMES]
        givens = [_fold(p.given, TitleSource.MARKUP).split() for p in shown if p.given]
        if (
            families
            and sum(len(f.replace(" ", "")) for f in families) >= ARTEFACT_MIN_CHARS
            and _names_in_order(text, families)
            and all(
                g and (g[0] in tokens or g[0][0] in tokens or "".join(x[0] for x in g) in tokens)
                for g in givens
            )
            and extracted <= len(persons)
        ):
            return replace(d, not_a_defect="the record's family names are in the reference text, in order")
        return d
    if (
        d.field == "title"
        and record.source_format is RecordSourceFormat.TEXT_REFERENCE
        and _titles_differ_in_part_number(d.before, d.after)
    ):
        # a part number printed after the record's whole title names another part of a series:
        # the difference stays (``verdict.text_title_part@2``)
        return d
    value = _fold(d.after, TitleSource.MARKUP)
    if len(value.replace(" ", "")) >= ARTEFACT_MIN_CHARS and _find(text, value) >= 0:
        return replace(d, not_a_defect="the record's value is in the reference text")
    if d.field in _VENUE_FIELDS and d.before and _written_form_follows(text, d.before, d.after):
        return replace(d, not_a_defect="the reference text prints a written form of the record's venue")
    if (
        any(ch.isalpha() for ch in value)
        and len(value.replace(" ", "")) < ARTEFACT_MIN_CHARS
        and _printed_unassigned(record, text, value)
    ):
        return replace(d, not_a_defect="the record's value is printed in the reference text")
    return _reading_check(record, d) or d


#: Fewest leading family names a list printed with "et al." must show (``verdict.rendered_text@1``).
ET_AL_MIN_NAMES: Final = 3


def _count(haystack: str, needle: str) -> int:
    """Token-bounded occurrences of ``needle`` in ``haystack``."""
    n, pos = 0, _find(haystack, needle)
    while pos >= 0:
        n += 1
        pos = _find(haystack, needle, pos + 1)
    return n


def _printed_unassigned(record: BibRecord, text: str, value: str) -> bool:
    """A short value occurs in the reference text more often than in all extracted fields
    together: one occurrence is printed but was assigned to no field."""
    source = TitleSource.PLAIN if record.source_format in PRINTED_SOURCE_FORMATS else TitleSource.LATEX
    in_fields = 0
    for fv in record.effective_fields().values():
        raw = fv.value if fv.value is not None else fv.raw
        if raw:
            in_fields += _count(_fold(raw, source), value)
    for p in record.authors:
        names = " ".join(x for x in (p.given, p.von, p.family, p.literal) if x)
        if names:
            in_fields += _count(_fold(names, TitleSource.MARKUP), value)
    return _count(text, value) > in_fields


READING_RULE: Final = "verdict.reading_alternative@1"
ENVELOPE_RULE: Final = "verdict.text_envelope@1"
_LINE_BREAK_REASONS: Final = frozenset({"line_break_in_identifier", "doi_reading_alternatives"})
#: Extraction reason code of a word whose line-end hyphen may or may not belong to it.
DEHYPHENATION_REASON: Final = "dehyphenation_ambiguous"
#: A hyphen at the end of a line of a ``.bbl`` or LaTeX source: a line break inside a word.
_LINE_END_HYPHEN: Final = re.compile(r"[-\u2010\u00ad][ \t]*\r?\n\s*")
_HYPHEN_CHARS: Final = dict.fromkeys(map(ord, "-\u2010\u2011\u2012\u2013\u00ad"))
#: Shortest value (letters and digits) whose presence in the text is trusted when hyphens are
#: ignored.
SQUASHED_MIN_CHARS: Final = 16


def _dehyphenated(text: str, source: TitleSource) -> str:
    """:func:`_fold` of ``text`` with its hyphens deleted, so "spin-skagome" and "spinskagome"
    agree; spaces still separate words."""
    decoded = normalize_title(text, source).decoded.translate(_HYPHEN_CHARS)
    return _fold(decoded, TitleSource.PLAIN)


def _reading_check(record: BibRecord, d: Difference) -> Difference | None:
    """``verdict.reading_alternative@1``: a difference of an entry read from typeset text that a
    line break of the text explains is not a defect of the reference:

    * a DOI printed in a PDF that differs from the record's only in hyphens (a line break
      inside a DOI may add one); for a pasted list only when the DOI's lines were joined
      (``line_break_in_identifier`` or ``doi_reading_alternatives``);
    * a ``.bbl`` or LaTeX item whose text, with its line-end hyphens joined, holds the record's
      value;
    * a field the extraction marked with another reading (``Uncertainty.alternatives``) that
      equals the record's value;
    * a field the extraction marked ``dehyphenation_ambiguous`` that equals the record's value,
      or whose reference text holds it, once hyphens are deleted (words still have to be
      separated alike: "ofent" is not "of ent").

    ``None`` when none applies. A hyphen printed inside a line ("waste-water") is never
    ignored: only the extraction knows where the lines end."""
    value = d.after if d.after is not None else d.record_value
    if not value:
        return None
    pdf = record.source_format is RecordSourceFormat.PDF_REFERENCE
    source = TitleSource.PLAIN if record.source_format in PRINTED_SOURCE_FORMATS else TitleSource.LATEX
    fv = record.effective_fields().get(d.field)
    entry_value = None if fv is None else (fv.value if fv.value is not None else fv.raw)
    # a pasted list: only a DOI whose lines were joined may have gained a hyphen
    broken = (
        record.source_format is RecordSourceFormat.TEXT_REFERENCE
        and fv is not None
        and bool(_LINE_BREAK_REASONS & set(fv.uncertainty.reasons))
    )

    def no_defect(why: str) -> Difference:
        return replace(d, not_a_defect=why, defect_rule=READING_RULE)

    if d.field == "doi" and (
        (pdf or broken)
        and entry_value
        and entry_value.casefold() != value.casefold()
        and entry_value.casefold().translate(_HYPHEN_CHARS) == value.casefold().translate(_HYPHEN_CHARS)
    ):
        return no_defect("the DOIs differ only in hyphens, which a line break of the typeset text may add")
    target = _fold(value, TitleSource.MARKUP)
    if not pdf:
        body = _reference_body(record.raw_text)
        joined = _LINE_END_HYPHEN.sub("", body)
        if (
            joined != body
            and len(target.replace(" ", "")) >= ARTEFACT_MIN_CHARS
            and _find(_fold(joined, source), target) >= 0
        ):
            return no_defect(
                "the record's value is in the reference text once its line-end hyphens are joined"
            )
    if fv is None or d.field == "doi":
        return None
    unc = fv.uncertainty
    if any(alt.reading and _fold(alt.reading, source) == target for alt in unc.alternatives):
        return no_defect("another reading of the typeset text is the record's value")
    if DEHYPHENATION_REASON in unc.reasons and entry_value:
        joined_value = _dehyphenated(value, TitleSource.MARKUP)
        if joined_value and _dehyphenated(entry_value, source) == joined_value:
            return no_defect("the values differ only in hyphens at an ambiguous line break")
        if len(joined_value.replace(" ", "")) >= SQUASHED_MIN_CHARS and (
            _find(_dehyphenated(_reference_body(record.raw_text), source), joined_value) >= 0
        ):
            return no_defect("the reference text holds the record's value at an ambiguous line break")
    return None


#: Most words a written venue may run past the extracted venue (``verdict.rendered_text@1``).
_VENUE_RUN: Final = 6


def _written_form_follows(text: str, extracted: str, record_venue: str) -> bool:
    """The extractor cut the printed venue short ("Fundam" of "Fundam. Informaticae"): the
    reference text, from where the extracted venue starts, continues it into a written form of
    the record's venue (``venue.written_form@2``). The written form must cover the whole
    extracted venue, so "Phys. Rev. D" never stands for "Physical Review"."""
    head = _fold(extracted, TitleSource.PLAIN).split()
    tokens = text.split()
    if not head:
        return False
    n = len(head)
    for start in range(len(tokens) - n + 1):
        if tokens[start : start + n] != head:
            continue
        for extra in range(1, _VENUE_RUN + 1):
            if start + n + extra > len(tokens):
                break
            if venue_written_form(" ".join(tokens[start : start + n + extra]), record_venue):
                return True
    return False


class _Add(Protocol):
    def __call__(
        self,
        name: str,
        op: DiffOp,
        correctable: bool,
        before: str | None,
        source: Candidate,
        after: str | None,
        get: Callable[[ProviderRecord], str | None],
        detail: str,
        aggregator_only: bool = False,
    ) -> None: ...


def _venue_field(record: BibRecord) -> str | None:
    fields = record.effective_fields()
    return next((n for n in ("journaltitle", "journal", "booktitle") if n in fields), None)


VENUE_FORM_RULE: Final = "venue.written_form@3"
_VENUE_STOP: Final = frozenset({"of", "the", "and", "on", "in", "for", "de", "la", "le", "des", "du", "a"})


def _venue_tokens(text: str) -> list[str]:
    folded = "".join(ch if ch.isalnum() else " " for ch in anyascii(strip_markup(text)).casefold())
    return [t for t in folded.split() if t not in _VENUE_STOP]


VENUE_UNCONFIRMED_RULE: Final = "verdict.venue_unconfirmed@1"
#: Words that name the kind of venue, not the venue (``verdict.venue_unconfirmed@1``).
_VENUE_GENERIC: Final = frozenset(
    {
        "proceedings", "proc", "international", "intl", "int", "conference", "conf", "journal",
        "j", "ieee", "acm", "annual", "annu", "symposium", "symp", "workshop", "transactions",
        "trans", "letters", "lett", "review", "rev", "science", "sciences", "sci", "research",
        "res", "advances", "adv", "bulletin", "bull", "series", "studies", "university", "press",
        "meeting", "congress", "track", "papers", "society", "soc",
    }
)  # fmt: skip


def _distinctive(text: str) -> list[str]:
    return [t for t in _venue_tokens(text) if t.isalpha() and len(t) >= 3 and t not in _VENUE_GENERIC]


def venues_clearly_differ(entry_venue: str, record_venue: str) -> bool:
    """``verdict.venue_unconfirmed@1``: the two venue names share nothing that could make one a
    written form of the other: no distinctive word in common, no word of one that abbreviates
    (is a prefix of) a word of the other, and neither name, spaces removed, contains the other.
    Names made only of generic words ("Proceedings", "Journal") never clearly differ."""
    mine, theirs = _distinctive(entry_venue), _distinctive(record_venue)
    if not mine or not theirs:
        return False
    if set(mine) & set(theirs):
        return False
    if any(b.startswith(a) or a.startswith(b) for a in mine for b in theirs):
        return False
    joined_mine = "".join(_venue_tokens(entry_venue))
    joined_theirs = "".join(_venue_tokens(record_venue))
    return not (joined_mine in joined_theirs or joined_theirs in joined_mine)


def venue_written_form(entry_venue: str, record_venue: str) -> bool:
    """``venue.written_form@2``: the entry's venue is a written form of the record's venue, so
    "venue differs" would not be true. Two forms qualify:

    * an abbreviation word by word: the same number of significant words, each entry word a
      prefix of the record's word ("Fundam. Informaticae" for "Fundamenta Informaticae"); a
      prefix has at least three letters, or is one letter next to a word of at least three
      ("MIS Q." for "MIS Quarterly");
    * a title with a parallel or subtitle part: the part before ``:`` or ``=`` (of either side)
      equals the other venue with spaces ignored ("Euro surveillance : bulletin Europeen ..."
      for "Eurosurveillance");
    * an abbreviation word by word of the record's title without its subtitle ("J Trauma" for
      "Journal of Trauma: Injury, Infection & Critical Care").

    Version 3 adds three forms (``venue.written_form@3``):

    * an acronym: one name is one word of two to six letters made of the first letter of each of
      the other's words, maybe with some later letters of it ("PNAS", "MNRAS" for "Monthly
      Notices of the Royal Astronomical Society", "ApJ" for "Astrophysical Journal"; "Br Med J"
      for "BMJ");
    * a contraction word by word: each entry word keeps the first letter and some later
      letters of the record's word, in order ("Natl" for "National", "Ed" for "Edition");
    * a leading article (Il, La, Der, The, ...) on one side only, a part word (``Series``,
      ``Section``) and a country or language tag after the entry's name ("USA", "U.S.A.",
      "Engl") are not part of the comparison.

    A word added or dropped ("Nature" for "Nature Communications") is not a written form."""
    mine, theirs = _venue_tokens(entry_venue), _venue_tokens(record_venue)
    if not mine or not theirs:
        return False
    if _venue_short_form(mine, theirs):
        return True
    initials = len(mine) >= 2 and any(len(a) >= 3 for a in mine)
    if len(mine) == len(theirs) and all(
        b.startswith(a) and (len(a) >= 3 or a == b or (initials and len(a) == 1))
        for a, b in zip(mine, theirs, strict=True)
    ):
        return True
    for head_text, other_text in ((entry_venue, record_venue), (record_venue, entry_venue)):
        cut = min((i for i in (head_text.find(":"), head_text.find("=")) if i > 0), default=-1)
        if cut <= 0:
            continue
        head = "".join(_venue_tokens(head_text[:cut]))
        other = "".join(_venue_tokens(other_text))
        if len(head) >= 8 and head == other:
            return True
    # an abbreviation of the record's title without its subtitle ("J Trauma" for "Journal of
    # Trauma: Injury, Infection & Critical Care"): standard abbreviations drop the subtitle
    cut = min((i for i in (record_venue.find(":"), record_venue.find("=")) if i > 0), default=-1)
    if cut > 0 and ":" not in entry_venue and "=" not in entry_venue:
        head_tokens = _venue_tokens(record_venue[:cut])
        if len(head_tokens) >= 1 and venue_written_form(entry_venue, record_venue[:cut]):
            return True
    return False


#: Leading articles of a venue name (``venue.written_form@3``).
_VENUE_ARTICLES: Final = frozenset(
    {"il", "lo", "la", "le", "les", "l", "der", "die", "das", "the", "el", "los"}
)
#: Country or language tags printed after an abbreviated venue name (``venue.written_form@3``).
_VENUE_TAGS: Final = frozenset({"usa", "us", "uk", "engl", "eng"})
#: Words naming a part of a venue (``Series A``), dropped from both names.
_VENUE_PARTS: Final = frozenset({"series", "ser", "section", "sect", "part", "pt"})


def _venue_core(tokens: list[str], *, entry: bool) -> list[str]:
    out = tokens[1:] if len(tokens) > 1 and tokens[0] in _VENUE_ARTICLES else list(tokens)
    out = [w for w in out if w not in _VENUE_PARTS]
    if entry:
        # "U.S.A." folds to "u s" (the stop list drops "a")
        if len(out) > 2 and out[-2:] == ["u", "s"]:
            out = out[:-2]
        elif len(out) > 1 and out[-1] in _VENUE_TAGS:
            out = out[:-1]
    return out


def _contracts(a: str, b: str) -> bool:
    """``a`` keeps the first letter of ``b`` and some later letters of it, in order."""
    if not a or not b or a[0] != b[0] or len(a) > len(b):
        return False
    it = iter(b[1:])
    return all(ch in it for ch in a[1:])


def _venue_short_form(mine: list[str], theirs: list[str]) -> bool:
    """The acronym, contraction and article forms of :func:`venue_written_form` (version 3)."""
    m, t = _venue_core(mine, entry=True), _venue_core(theirs, entry=False)
    if not m or not t:
        return False
    for one, many in ((m, t), (t, m)):
        if (
            len(one) == 1
            and len(many) >= 2
            and 2 <= len(one[0]) <= 6
            and one[0].isalpha()
            and _acronym_of(one[0], many)
        ):
            return True
    if m == t and (m != mine or t != theirs):
        return True
    return (
        len(m) == len(t)
        and any(len(a) >= 3 for a in m)
        and all(a == b or _contracts(a, b) for a, b in zip(m, t, strict=True))
    )


def _acronym_of(word: str, words: list[str]) -> bool:
    """``word`` splits into one piece per word of ``words``, in order, each piece the first
    letter of its word and maybe some later letters of it ("pnas", "apj" for "astrophysical
    journal")."""
    if not words:
        return not word
    head, rest = words[0], words[1:]
    for cut in range(1, len(word) - len(rest) + 1):
        if _contracts(word[:cut], head) and _acronym_of(word[cut:], rest):
            return True
    return False


BOOK_SERIES_RULE: Final = "verdict.book_series@1"
_WHOLE_BOOK_KINDS: Final = frozenset({WorkKind.BOOK, WorkKind.EDITED_BOOK})


def _whole_book(members: Sequence[Candidate]) -> bool:
    """``verdict.book_series@1``: the adopted record is a whole book (or edited volume), whose
    container title is the series it appeared in."""
    return bool(members) and members[0].provider_record.work_kind in _WHOLE_BOOK_KINDS


def _container(r: ProviderRecord) -> str | None:
    """The record's venue name; an e-book platform's name is no venue."""
    if not r.container_title or PLATFORM_VENUE_FLAG in r.flags:
        return None
    return strip_markup(r.container_title)


def _version_specific(
    record: BibRecord,
    entry: WorkView,
    members: Sequence[Candidate],
    views: Sequence[WorkView],
    may_add: frozenset[str],
    add: _Add,
    venue_index: VenueIndex | None,
) -> None:
    series = _entry_raw(record, "series")

    def container(r: ProviderRecord) -> str | None:
        # ``verdict.book_series@1`` for chapters: a container that is the series the entry
        # names in ``series`` is not the volume its ``booktitle`` names
        text = _container(r)
        return None if text is None or is_entry_series(series, text) else text

    # DBLP's journal and booktitle are its own short venue names ("NeurIPS", "IEEE Trans.
    # Pattern Anal. Mach. Intell."): they may confirm the entry's venue but are never proposed,
    # and an entry venue that differs from one is not evidence of a wrong venue.
    full_names = [c for c in members if c.provider_record.provider not in SHORT_VENUE_PROVIDERS]
    full_views = [v for c, v in zip(members, views, strict=True) if c in full_names]
    # ``verdict.book_series@1``: the container of a whole book is its series, not a venue the
    # reference must print; a typeset book reference's "venue" is usually its publisher
    adopted = None if _whole_book(members) else _adopt(full_names, container)
    if adopted is not None:
        src, text, agg = adopted
        vfield = _venue_field(record)
        if entry.venue is None:
            name = "journal" if record.entry_type == "article" else "booktitle"
            inferred = _inferred_generic(record, src.provider_record.work_kind)
            if inferred is not None:
                # an entry read from typeset text has no written type: a reference to a journal
                # article or a paper that prints no venue lacks it (unless the extractor missed
                # it, which the rendered-text check finds)
                name = "journal" if inferred == "article" else "booktitle"
                if vfield is None:
                    add(name, DiffOp.ADD, True, None, src, text, container, "container missing", agg)
            elif vfield is None and name in may_add:
                add(name, DiffOp.ADD, True, None, src, text, container, "container missing", agg)
        elif (
            vfield is not None
            and not _preprint_cited_as_preprint(record, vfield, src.provider_record)
            # ``uncertain``: one name's words inside the other's is no venue difference to state
            and not any(
                compare_venue(entry, v, venue_index)[0] in ("same", UNCERTAIN) for v in views if v.venue
            )
            and any(
                v.venue for c, v in zip(full_names, full_views, strict=True) if container(c.provider_record)
            )
            and not any(
                venue_written_form(_entry_raw(record, vfield) or "", c)
                for c in (container(m.provider_record) for m in full_names)
                if c
            )
            and not _text_venue_part_agrees(record, _entry_raw(record, vfield) or "", full_names, venue_index)
            # ``match.script@1``: a venue name translated from another script is not compared
            and not any(
                _scripts_differ(_entry_raw(record, vfield), c)
                for c in (container(m.provider_record) for m in full_names)
                if c
            )
            and not _venue_is_publisher(record, vfield, members)
        ):
            # a chapter of a series volume (``verdict.book_series@1``): the entry names neither
            # the volume nor its series, but whether it should name the volume or the series is
            # not known, so no value is proposed
            series_volume = SERIES_CONTAINER_FLAG in src.provider_record.flags
            add(
                vfield,
                DiffOp.CHANGE,
                False,
                _entry_raw(record, vfield),
                src,
                None if series_volume else text,
                container,
                "venue differs",
                agg,
            )

    # volume, number, publisher: plain comparison after normalization
    def simple(name: str, entry_names: tuple[str, ...], get: Callable[[ProviderRecord], str | None]) -> None:
        found = _adopt(members, get)
        if found is None:
            return
        src, text, agg = found
        present = next((n for n in entry_names if _entry_raw(record, n) is not None), None)
        if present is None:
            if name in may_add:
                add(name, DiffOp.ADD, True, None, src, text, get, f"{name} missing", agg)
            return
        before = _entry_raw(record, present)
        entry_value = record.effective_fields()[present]
        value = entry_value.value if entry_value.value is not None else before
        norm = _norm if name == "publisher" else _norm_number
        if any(norm(get(c.provider_record)) == norm(value) for c in members if get(c.provider_record)):
            return
        if (
            name != "publisher"
            and record.source_format is RecordSourceFormat.TEXT_REFERENCE
            and _roman_or_number(value) is not None
            and any(
                _roman_or_number(get(c.provider_record)) == _roman_or_number(value)
                for c in members
                if get(c.provider_record)
            )
        ):
            # ``verdict.numeral_system@1``: "XII" and "12", "iii" and "3": the numeral system is
            # the list's style, not a difference (pasted references)
            return
        add(present, DiffOp.CHANGE, True, before, src, text, get, f"{present} differs", agg)

    simple("volume", ("volume",), lambda r: r.volume)
    simple("number", ("number", "issue"), lambda r: r.issue)
    simple("publisher", ("publisher",), lambda r: strip_markup(r.publisher) if r.publisher else None)

    # pages (article numbers included)
    def pages_text(r: ProviderRecord) -> str | None:
        p = record_view(r).pages
        return None if p is None else p.bibtex()

    adopted_pages = _adopt(members, pages_text)
    if adopted_pages is not None:
        src, text, agg = adopted_pages
        if entry.pages is None:
            if _entry_raw(record, "pages") is None and "pages" in may_add:
                add("pages", DiffOp.ADD, True, None, src, text, pages_text, "pages missing", agg)
        elif entry.pages.kind is not None and not any(
            compare_pages(entry, v)[0] in ("same", "missing") for v in views if v.pages is not None
        ):
            add(
                "pages",
                DiffOp.CHANGE,
                True,
                _entry_raw(record, "pages"),
                src,
                text,
                pages_text,
                "pages differ",
                agg,
            )

    # doi
    def doi_of(r: ProviderRecord) -> str | None:
        return r.identifiers.doi

    member_dois = {c.provider_record.identifiers.doi for c in members if c.provider_record.identifiers.doi}
    if entry.dois:
        if not (member_dois & set(entry.dois)) and not _doi_alias(entry, members):
            found_doi = _adopt(members, doi_of)
            if found_doi is not None:
                src, text, agg = found_doi
                add(
                    "doi",
                    DiffOp.CHANGE,
                    False,
                    _entry_raw(record, "doi"),
                    src,
                    text,
                    doi_of,
                    "doi differs",
                    agg,
                )
    else:
        own = [
            c
            for c in members
            if c.provider_record.provider in _DOI_REGISTRIES
            and c.provider_record.identifiers.doi
            and not (
                version_class(entry.work_kind) == "published"
                and (c.provider_record.identifiers.doi or "").startswith(ARXIV_DOI_PREFIX)
            )
        ]
        found = _first(own, doi_of)
        if found is not None and "doi" in may_add:
            src, text = found
            add("doi", DiffOp.ADD, True, None, src, text, doi_of, "doi missing")

    # entry type: a registry's work type before an aggregator's
    type_src = next((c for c in members if not _is_aggregator(c)), members[0])
    type_agg = _is_aggregator(type_src)
    type_view = views[list(members).index(type_src)]
    best_kind = type_src.provider_record.work_kind
    mapped = BIBTEX_TYPE.get(best_kind)

    def type_of(r: ProviderRecord) -> str | None:
        return BIBTEX_TYPE.get(r.work_kind)

    if record.entry_type in _GENERIC_TYPES:
        if mapped is not None:
            add(
                "@type",
                DiffOp.CHANGE,
                True,
                record.entry_type,
                type_src,
                mapped,
                type_of,
                "type generic",
                type_agg,
            )
    elif (
        entry.work_kind not in _WILDCARD_KINDS
        and best_kind not in _WILDCARD_KINDS
        and not kinds_compatible(entry.work_kind, best_kind, fragment=type_view.is_fragment)
        and not _notice_as_article(entry, type_src.provider_record, record.entry_type)
    ):
        add(
            "@type",
            DiffOp.CHANGE,
            False,
            record.entry_type,
            type_src,
            mapped if mapped != record.entry_type else None,
            type_of,
            f"type {entry.work_kind.value} vs {best_kind.value}",
            type_agg,
        )


NOTICE_TYPE_RULE: Final = "verdict.notice_type@1"


def _notice_as_article(entry: WorkView, r: ProviderRecord, entry_type: str) -> bool:
    """``verdict.notice_type@1``: an entry whose title makes it a notice ("Erratum to ...",
    "Correction to ...") and a record whose own title is a notice of the same kind are the same
    kind of work, whatever type the registry files it under (Crossref files most errata as
    ``journal-article``), when that type is the entry's written type. An ``@article`` citing an
    erratum is then not of the wrong type."""
    if entry.work_kind is not WorkKind.NOTICE or not r.title:
        return False
    if notice_kind(title_key(r.title, TitleSource.MARKUP)) is None:
        return False
    return BIBTEX_TYPE.get(r.work_kind) == entry_type


def _logical_key(record: BibRecord) -> str:
    if record.logical_key:
        return record.logical_key
    if record.key:
        return f"key:{record.key.casefold()}"
    return record.record_id


def _to_field_diffs(
    record: BibRecord, diffs: Iterable[Difference], basis: DiffBasis
) -> tuple[FieldDiff, ...]:
    out: list[FieldDiff] = []
    for d in diffs:
        if d.after is None or d.aggregator_only:
            continue
        if d.op is DiffOp.CHANGE and (d.before is None or d.before == d.after):
            continue
        out.append(
            FieldDiff(
                record_id=record.record_id,
                logical_key=_logical_key(record),
                key=record.key,
                field=d.field,
                op=d.op,
                before=d.before if d.op is not DiffOp.ADD else None,
                after=d.after,
                basis=basis,
                evidence=(d.source.provider_record.evidence,),
                agreeing_lineages=d.agreeing,
            )
        )
    return tuple(out)


# -- the decision ----------------------------------------------------------------------------


def _alternatives(
    resolution: Resolution, best: MatchResult | None, cfg: MatchingConfig, extra: Iterable[str] = ()
) -> tuple[MatchResult, ...]:
    keep = set(extra)
    best_id = None if best is None else best.candidate_id
    return tuple(
        a.result
        for a in resolution.assessments
        if a.result.candidate_id != best_id
        and (a.result.total_weight >= cfg.lower or a.result.candidate_id in keep)
    )


#: Entry fields that name a container for :func:`version_conflict`.
_VENUE_FIELDS: Final = ("journal", "journaltitle", "booktitle")


def version_conflict(record: BibRecord, adopted: ProviderRecord) -> str | None:
    """``verdict.version_conflict@1``: the adopted record is a preprint but the entry names a
    container that is not a preprint server (``booktitle = {Proceedings of ...}`` next to an
    arXiv DOI). The entry then describes a published version while its identifier names the
    preprint; the difference is identity-relevant and nothing is adopted from the preprint."""
    if version_class(adopted.work_kind) != "preprint":
        return None
    fields = record.effective_fields()
    for name in _VENUE_FIELDS:
        fv = fields.get(name)
        if fv is None or not _venue_read_reliably(record, fv):
            continue
        text = fv.value or fv.raw
        if text and text.strip() and not is_preprint_venue(text, TitleSource.PLAIN):
            return f"the record is a preprint; the entry names the container {name}"
    return None


def _preprint_cited_as_preprint(record: BibRecord, vfield: str, adopted: ProviderRecord) -> bool:
    """``verdict.preprint_container@1``: a pasted reference (``TEXT_REFERENCE``) whose container
    is a preprint marker or server ("Preprint, arXiv.", "[Preprint]. arXiv.") cites the
    preprint record it matched: its
    container names the preprint server in a style's words, not another venue. Any other
    container read from text still makes a venue difference, reliably read or not (a difference
    on a field not read reliably is held back by the envelope, never dropped)."""
    if record.source_format is not RecordSourceFormat.TEXT_REFERENCE:
        return False
    if version_class(adopted.work_kind) != "preprint":
        return False
    return is_preprint_venue(_entry_raw(record, vfield) or "", TitleSource.PLAIN)


def _scripts_differ(a: str | None, b: str | None) -> bool:
    """``match.script@1``: two names written in different scripts (see :func:`text_script`)."""
    sa, sb = text_script(a), text_script(b)
    return sa is not None and sb is not None and sa != sb


TEXT_PREPRINT_RULE: Final = "verdict.text_preprint@1"
TEXT_VERSION_DOI_RULE: Final = "verdict.text_version_doi@1"


def _text_version_doi(
    record: BibRecord, resolution: Resolution, candidates: Mapping[str, Candidate]
) -> str | None:
    """``verdict.text_version_doi@1``: a pasted reference whose own identifier resolves to a
    preprint record while the reference names a published container read reliably
    (:func:`version_conflict`). ``None`` when the rule does not apply, else the reason."""
    if record.source_format is not RecordSourceFormat.TEXT_REFERENCE:
        return None
    for a in resolution.assessments:
        c = candidates.get(a.result.candidate_id)
        if not a.id_candidate or c is None:
            continue
        why = version_conflict(record, c.provider_record)
        if why is not None:
            return f"{a.result.candidate_id}: {why}"
    return None


def _preprint_cited_published_found(record: BibRecord, entry: WorkView, found: Candidate) -> str | None:
    """``verdict.text_preprint@1``: a pasted reference (``TEXT_REFERENCE``) that names a preprint
    (an arXiv id, or a preprint server or marker as its venue) matched by a search to a record
    that is not a preprint: another version of the work. ``None`` when the rule does not apply,
    else the reason."""
    if record.source_format is not RecordSourceFormat.TEXT_REFERENCE:
        return None
    r = found.provider_record
    if version_class(r.work_kind) == "preprint":
        return None
    venue = next((_entry_raw(record, n) for n in _VENUE_FIELDS_TEXT if _entry_raw(record, n)), None)
    eprint = _entry_raw(record, "eprint")
    if entry.arxiv is None and not eprint and not (venue and is_preprint_venue(venue, TitleSource.PLAIN)):
        return None
    return f"{found.candidate_id}: {r.work_kind.value} record for a reference to a preprint"


_VENUE_FIELDS_TEXT: Final = ("journal", "booktitle", "publisher", "howpublished")


AUTHOR_FORMS_RULE: Final = "verdict.author_forms@1"
_FAMILY_PARTS: Final = re.compile(r"[\s\-\u2010\u2011]+")


def _with_parts(keys: FamilyKeys, person: Person) -> FamilyKeys:
    """The family keys of a record's person plus the key of each part of a compound family
    (``Garc\u00eda M\u00e1rquez``: ``garcia``, ``marquez``): Spanish and Portuguese references
    commonly print one part of a compound family name. A family with a name particle
    (``De Los Reyes``) is not split."""
    family = person.family or ""
    words = [x for x in _FAMILY_PARTS.split(family) if x]
    if any(w.casefold() in PARTICLES for w in words):
        return keys  # ``De Los Reyes``, ``van der Berg``: particles, not a compound of two names
    parts = [fold_name(x) for x in words]
    if len(parts) < 2 or person.literal is not None:
        return keys
    return keys.with_family(*(p for p in parts if len(p) >= 3))


def _authors_not_different(entry: WorkView, view: WorkView) -> bool:
    """``verdict.author_forms@1``: author lists that differ only in a form a registry or a
    citation style produces are no difference to state:

    * the names are written in different scripts (``Wang W`` against a record in Chinese
      characters, ``Schukin`` against Cyrillic; ``match.script@1``): not comparable;
    * one part of a record's compound family is printed (``Garc\u00eda J`` for ``Garc\u00eda
      M\u00e1rquez, Juan``), name by name in order.

    A record that lists fewer authors than the reference is not withdrawn here (a reference that
    added an author looks the same): :func:`_record_authors_subset` makes it no link. Another
    order of the same authors stays a difference (the corpus's ``A-SWAP``). It only withdraws a
    difference; it never adds one."""
    if not names_comparable_views(entry, view):
        return True
    mine = list(entry.author_families)
    theirs = [_with_parts(k, p) for k, p in zip(view.author_families, view.authors, strict=False)]
    if len(theirs) != len(view.author_families) or not mine or not theirs:
        return False
    if len(mine) == len(theirs) or entry.authors_truncated or view.authors_truncated:
        n = min(len(mine), len(theirs))
        if all(families_compatible(mine[i], theirs[i]) for i in range(n)):
            return True
    return False


AUTHOR_SUBSET_RULE: Final = "verdict.registry_author_subset@1"


def _record_authors_subset(entry: WorkView, views: Sequence[WorkView]) -> bool:
    """``verdict.registry_author_subset@1``: every record with authors lists fewer authors than
    the reference, each of them one of the reference's authors in the same order. A registry
    deposit that holds the first author only, and a reference that added an author, look the
    same: neither a difference nor a certified link is stated (no link). Pasted references
    only (a reading of text may also have split one name into two); a ``.bib`` entry keeps
    the difference."""
    mine = list(entry.author_families)
    with_authors = [v for v in views if v.author_families]
    if not mine or not with_authors:
        return False
    for view in with_authors:
        theirs = [_with_parts(k, p) for k, p in zip(view.author_families, view.authors, strict=False)]
        if len(theirs) != len(view.author_families) or len(theirs) >= len(mine):
            return False
        at = 0
        for fam in theirs:
            while at < len(mine) and not families_compatible(fam, mine[at]):
                at += 1
            if at == len(mine):
                return False
            at += 1
    return True


def _text_unsplit_names_agree(record: BibRecord, entry: WorkView, members: Sequence[Candidate]) -> bool:
    """``authors.unsplit_name@1`` for a pasted reference (``TEXT_REFERENCE``): its authors agree
    family by family with a record whose names are held whole in the family field (DataCite
    software records: ``familyName: "Ada Lovelace"``), compared by their last word. A registry's
    way of storing names is no difference; the rule only withdraws one."""
    if record.source_format is not RecordSourceFormat.TEXT_REFERENCE or not entry.author_families:
        return False
    return any(
        compare_authors(entry, unsplit_name_view(c.provider_record))[0] == "all_family"
        for c in members
        if c.provider_record.authors
    )


TEXT_VENUE_PART_RULE: Final = "verdict.text_venue_part@1"
#: Trailing volume, issue or page numbers glued to a venue read from text ("MIS Q. 2", "Nature 5(2)").
_TRAILING_NUMBERS: Final = re.compile(r"[\s,;.:]*\d[\d()\s:;,.\u2013\-]*$")


def _text_venue_parts(raw: str) -> list[str]:
    """The shorter readings of a venue read from text: the part before its first comma (a
    publisher or place read into the venue, "Lecture Notes in Computer Science, Springer") and
    the venue without trailing numbers (a volume read into it, "MIS Q. 2")."""
    parts: list[str] = []
    for text in (raw.split(",", 1)[0], raw):
        for form in (text, _TRAILING_NUMBERS.sub("", text)):
            form = form.strip(" ,;.:")
            if form and form != raw.strip() and any(ch.isalpha() for ch in form) and form not in parts:
                parts.append(form)
    return parts


def _text_venue_part_agrees(
    record: BibRecord, raw: str, members: Sequence[Candidate], index: VenueIndex | None
) -> bool:
    """``verdict.text_venue_part@1``: a venue read from a pasted reference (``TEXT_REFERENCE``)
    whose shorter reading (:func:`_text_venue_parts`) names the record's venue, its series or one
    of its short titles is no venue difference: the extra words are the reader's boundary, not
    the author's venue. It only withdraws a difference; it never adds one."""
    if record.source_format is not RecordSourceFormat.TEXT_REFERENCE or not raw:
        return False
    parts = _text_venue_parts(raw)
    for c in members:
        r = c.provider_record
        names = [n for n in (r.container_title, *r.short_container_titles) if n]
        for part in parts:
            for name in names:
                if (
                    venue_written_form(part, strip_markup(name))
                    or venues_equivalent(
                        part,
                        strip_markup(name),
                        source_a=TitleSource.PLAIN,
                        source_b=TitleSource.MARKUP,
                        short_titles=r.short_container_titles,
                        index=index,
                    ).equivalent
                ):
                    return True
    return False


#: A name after the title that may be a journal, a publisher or a school (plain-text readers).
_CONTAINER_ROLE_UNCERTAIN: Final = "container_role_uncertain"


def _venue_read_reliably(record: BibRecord, fv: FieldValue) -> bool:
    """A container of a pasted reference (``TEXT_REFERENCE``) is the basis of
    ``verdict.version_conflict@1`` only when it was read at HIGH with no reason
    that its role or its boundary is uncertain ("Preprint, arXiv" read as a journal at MEDIUM,
    ``container_role_uncertain``): a field not read reliably is never the basis of a mismatch
    (VERIFICATION_PROTOCOL.md section 7.3). Other inputs are unchanged."""
    if record.source_format is not RecordSourceFormat.TEXT_REFERENCE:
        return True
    u = fv.uncertainty
    if u.confidence.rank < Confidence.HIGH.rank:
        return False
    return not ({_CONTAINER_ROLE_UNCERTAIN} | IDENTITY_UNRELIABLE_REASONS) & set(u.reasons)


MERGED_VERSIONS_RULE: Final = "verdict.merged_versions@1"
MERGED_PREPRINT_RULE: Final = "verdict.merged_versions_preprint@1"


def _merged_versions_only(members: Sequence[Candidate]) -> str | None:
    """``verdict.merged_versions@1``: no record of the matched work is a registry of record's
    (:data:`~citeproof.core.matching.queries.RECORD_REGISTRIES`: Crossref, DataCite, DBLP,
    arXiv, PubMed), and one of them is an aggregator's that merged a preprint with its
    published version (``openalex.preprint_doi_moved``). Which version such a record describes
    is not known, so it is not certified as the cited work; a registry of record in the work
    confirms it."""
    if not members or any(c.provider_record.provider in RECORD_REGISTRIES for c in members):
        return None
    merged = sorted(c.candidate_id for c in members if is_merged_work(c))
    return None if not merged else f"{','.join(merged)}: a preprint and its published version merged"


def _merged_work_preprint(
    entry: WorkView, best: CandidateAssessment, resolution: Resolution, candidates: Mapping[str, Candidate]
) -> str | None:
    """``verdict.merged_versions_preprint@1``: the best candidate is a preprint-class record,
    the entry does not cite a preprint (its version class is not ``preprint``) and states a
    detail of a published version (a volume, pages, or a venue the preprint record does not
    name), and an aggregator's merged work (``openalex.preprint_doi_moved``) that is a MATCH
    holds the same work (same or version-related cluster), with no registry of record's
    published record of it among the matches. The merged work says the cited work also has a
    published version, and the entry describes that one: a preprint record, which carries no
    published venue or pages to compare, never certifies it. An entry with nothing but authors,
    title and year names no version, and the preprint record stays its match."""
    if version_class(best.work_kind) != "preprint" or version_class(entry.work_kind) == "preprint":
        return None
    venue = next((c.level for c in best.result.comparisons if c.field == "venue"), None)
    if not (entry.volume or entry.pages or (entry.venue is not None and venue != "same")):
        return None
    cluster = best.result.work_cluster_id
    near = [
        a
        for a in resolution.assessments
        if a.result.decision is MatchDecision.MATCH
        and a.result.candidate_id in candidates
        and resolution.version_related(cluster, a.result.work_cluster_id)
    ]
    merged = sorted(a.result.candidate_id for a in near if is_merged_work(candidates[a.result.candidate_id]))
    if not merged:
        return None
    if any(
        version_class(a.work_kind) == "published"
        and candidates[a.result.candidate_id].provider_record.provider in RECORD_REGISTRIES
        for a in near
    ):
        return None
    return (
        f"{best.result.candidate_id}: a preprint of the work {','.join(merged)} merged with its "
        "published version; the entry does not cite the preprint"
    )


def merged_versions_unconfirmed(
    entry: WorkView, best: CandidateAssessment, resolution: Resolution, candidates: Mapping[str, Candidate]
) -> tuple[str, str] | None:
    """``(rule, detail)`` when the best candidate, a search candidate, is not certified because
    an aggregator merged a preprint and its published version and no registry of record says
    which one is cited, else ``None``:

    * ``verdict.merged_versions@1``: the adopted records hold no registry of record's record
      (:func:`_merged_versions_only`);
    * ``verdict.merged_versions_preprint@1``: the best is the preprint's record, and the entry
      does not cite a preprint (:func:`_merged_work_preprint`).

    Row 8 of the verdict table and the search phase (VERIFICATION_PROTOCOL.md section 9.4) use
    this one predicate: the search does not stop on a match the verdict would refuse to link,
    so the registries of record after the aggregator in the search order are still asked."""
    if best.id_candidate:
        return None
    merged = _merged_versions_only(adopted_set(best, resolution, candidates))
    if merged is not None:
        return MERGED_VERSIONS_RULE, merged
    preprint = _merged_work_preprint(entry, best, resolution, candidates)
    return None if preprint is None else (MERGED_PREPRINT_RULE, preprint)


def _below_title_floor(entry: WorkView, cand: Candidate, cfg: MatchingConfig) -> str | None:
    """Why the identifier record's title is another title (``title.floor@1`` false, and the
    title not contained in the entry's), or ``None``."""
    view = record_view(cand.provider_record)
    best = title_similarity(entry, view)
    if best is None or best[0] >= cfg.title_floor or title_contained(entry, view):
        return None
    return f"{cand.candidate_id}: title score {best[0]:.6f} < title_floor {cfg.title_floor}"


def _step(step: str, rule: str, result: str, detail: str = "") -> TraceStep:
    return TraceStep(step=step, rule=rule, result=result, detail=detail)


def _all_records(inp: VerdictInputs) -> tuple[ProviderRecord, ...]:
    seen: dict[tuple[str, str, str], ProviderRecord] = {}
    for c in inp.candidates:
        r = c.provider_record
        seen.setdefault((r.provider, r.provider_record_id, r.evidence.evidence_id), r)
    for lk in inp.lookups:
        for r in lk.records:
            seen.setdefault((r.provider, r.provider_record_id, r.evidence.evidence_id), r)
    return tuple(seen[k] for k in sorted(seen))


def _retraction(
    inp: VerdictInputs, subject: CandidateAssessment | None, candidates: Mapping[str, Candidate]
) -> RetractionReport:
    if subject is None:
        return retraction_mod.not_checked()
    cluster = subject.result.work_cluster_id
    members = [
        candidates[a.result.candidate_id].provider_record
        for a in inp.resolution.assessments
        if a.result.work_cluster_id == cluster and a.result.candidate_id in candidates
    ]
    keys = retraction_mod.subject_keys(members)
    if not keys:
        return retraction_mod.not_checked()
    sources = retraction_mod.source_outcomes(inp.lookups, keys)
    return retraction_mod.synthesize(keys, _all_records(inp), sources)


def _points_elsewhere_diffs(
    record: BibRecord,
    elsewhere: Sequence[CandidateAssessment],
    target: CandidateAssessment | None,
    candidates: Mapping[str, Candidate],
    entry_kind: WorkKind,
) -> tuple[FieldDiff, ...]:
    """Section 14.3: the entry's own ``doi`` field resolves to another work: CHANGE it to the
    DOI of the search target when that DOI comes from its own registry (Crossref or DataCite)
    and is not an arXiv DOI for a published entry; otherwise REMOVE it."""
    before = _entry_raw(record, "doi")
    if before is None:
        return ()
    doi_elsewhere = [
        a
        for a in elsewhere
        if (q := candidates[a.result.candidate_id].query.identifier) is not None
        and q.type is IdentifierType.DOI
    ]
    if not doi_elsewhere:
        return ()
    refs = [candidates[a.result.candidate_id].provider_record.evidence for a in doi_elsewhere]
    target_doi = None
    if target is not None:
        prec = candidates[target.result.candidate_id].provider_record
        doi = prec.identifiers.doi
        arxiv_for_published = (
            doi is not None and doi.startswith(ARXIV_DOI_PREFIX) and version_class(entry_kind) == "published"
        )
        if prec.provider in _DOI_REGISTRIES and not arxiv_for_published:
            target_doi = doi
        refs.insert(0, prec.evidence)
    evidence = tuple({(r.evidence_id, r.json_paths): r for r in refs}.values())
    common = {
        "record_id": record.record_id,
        "logical_key": _logical_key(record),
        "key": record.key,
        "field": "doi",
        "evidence": tuple(sorted(evidence, key=lambda r: (r.evidence_id, r.json_paths))),
    }
    if target_doi is not None and target_doi != before:
        return (
            FieldDiff(
                **common, op=DiffOp.CHANGE, before=before, after=target_doi, basis=DiffBasis.SEARCH_MATCH
            ),
        )
    return (
        FieldDiff(**common, op=DiffOp.REMOVE, before=before, after=None, basis=DiffBasis.IDENTIFIER_LOOKUP),
    )


def _version_unknown(
    record: BibRecord, entry: WorkView, best: CandidateAssessment, candidates: Mapping[str, Candidate]
) -> str | None:
    """``verdict.version_unknown@1``: a reference with a generic type (``@misc``), no venue and
    no identifier, matched by search to a journal, proceedings or chapter record that differs in
    an identity field. Such a reference often cites the preprint of the paper, whose title and
    author list may be those the entry gives; the differences prove nothing about the cited
    version. ``None`` when the rule does not apply, else the reason."""
    if best.id_candidate or entry.venue is not None or entry.cluster_keys:
        return None
    if (record.entry_type or "").casefold() not in _UNPLACED_TYPES:
        return None
    kind = candidates[best.result.candidate_id].provider_record.work_kind
    if kind not in _PUBLISHED_KINDS:
        return None
    return f"{best.result.candidate_id}: {kind.value} record for an entry that names no version"


REPOSITORY_COPY_RULE: Final = "verdict.repository_copy@1"
_ARTICLE_KINDS: Final = frozenset({WorkKind.JOURNAL_ARTICLE, WorkKind.PROCEEDINGS_ARTICLE})


def _repository_copy(entry: WorkView, r: ProviderRecord) -> str | None:
    """``verdict.repository_copy@1``: a DataCite record of a journal or proceedings article that
    names no container is a repository's deposit of a copy (Zenodo, an institutional archive),
    not the published article. When the entry names a venue and did not give that DOI itself, the
    deposit is not the cited version. ``None`` when the rule does not apply, else the reason."""
    if r.provider != "datacite" or r.work_kind not in _ARTICLE_KINDS or r.container_title:
        return None
    if entry.venue is None:
        return None
    return f"{r.work_kind.value} deposit without a container; the entry names a venue"


def decide(
    inp: VerdictInputs,
    *,
    matching: MatchingConfig,
    verdict: VerdictConfig,
    relevance: ProviderRelevanceTable,
) -> VerificationResult:
    """Apply the decision table to one entry (see the module docstring), then the read-tier
    envelope of a plain-text reference (VERIFICATION_PROTOCOL.md section 7.3)."""
    record = inp.record
    if record.read_tier is ReadTier.UNREADABLE:
        return _not_read(inp, verdict, relevance)
    tier = record.read_tier if record.source_format is RecordSourceFormat.TEXT_REFERENCE else None
    reliable = identity_fields_high(record) if tier is not None else None
    entry = inp.entry if inp.entry is not None else entry_view(record, inp.work_kind)
    resolution = inp.resolution
    candidates = {c.candidate_id: c for c in inp.candidates if c.record_id == record.record_id}
    coverage = build_coverage(inp.lookups, inp.work_kind, relevance, inp.roles, inp.ra)
    identifiers = entry_identifiers(record, entry)
    checks = check_identifiers(identifiers, inp.lookups, inp.evidence, inp.ra)
    min_reachable = verdict.min_reachable_providers_for_fabrication
    signal_inputs = SignalInputs(
        record=record,
        entry=entry,
        resolution=resolution,
        candidates=candidates,
        lookups=inp.lookups,
        evidence=inp.evidence,
        coverage=coverage,
        checks=checks,
        relevance=relevance,
        matching=matching,
        min_reachable=min_reachable,
        as_of_year=inp.as_of_year,
        venue_index=inp.venue_index,
    )
    signals = extract_signals(signal_inputs)
    thresholds = VerdictThresholds(
        min_strong_signal_groups=verdict.min_strong_signal_groups,
        min_reachable_providers=min_reachable,
    )
    trace: list[TraceStep] = list(resolution.trace)
    trace.extend(
        _step("signal", "verdict.signals@1", s.code, f"{s.strength.value}; {s.detail}") for s in signals
    )
    trace.extend(
        _step(
            "identifier.check",
            "verdict.identifier_check@1",
            "unchecked",
            f"{c.identifier.key}: {c.unchecked_reason}",
        )
        for c in checks
        if not c.checked
    )
    trace.extend(_registry_inconsistencies(identifiers, inp.ra, inp.lookups))

    reachable = reachable_search_providers(coverage)
    facts = (
        f"reachable={','.join(reachable) or '-'} "
        f"unchecked={','.join(c.identifier.key for c in checks if not c.checked) or '-'} "
        f"strong_groups={','.join(g.value for g in strong_groups(signals)) or '-'} "
        f"policy={verdict.policy_version}"
    )
    best = resolution.best
    any_match = any(a.result.decision is MatchDecision.MATCH for a in resolution.assessments)

    def result(
        row: int,
        v: Verdict,
        *,
        best_match: MatchResult | None,
        extra: Iterable[str] = (),
        diffs: tuple[FieldDiff, ...] = (),
        subject: CandidateAssessment | None = None,
        detail: str = "",
    ) -> VerificationResult:
        steps = [*trace, _step("verdict", POLICY_RULE, f"row {row}: {v.value}", f"{detail} {facts}".strip())]
        basis_why = (
            text_basis_unreliable(record)
            if tier is ReadTier.READABLE
            and reliable
            and (v in ACCUSING_VERDICTS or v is Verdict.METADATA_MISMATCH)
            else None
        )
        if basis_why is not None:
            # every field an accusation or an identity difference could rest on must have been
            # read reliably, not only the title, authors and year (``verdict.text_basis@1``)
            steps.append(
                _step("verdict", TEXT_BASIS_RULE, f"{v.value} -> {Verdict.UNVERIFIED.value}", basis_why)
            )
            v = Verdict.UNVERIFIED
            diffs = ()
            subject = None
            if best_match is not None and best_match.decision is MatchDecision.MATCH:
                best_match = None
        if tier is not None and not (tier is ReadTier.READABLE and reliable) and _capped_by_envelope(v, tier):
            # the reference was not read reliably enough to accuse it, to charge it with an
            # identity difference or to correct it: it stays unverified, and nothing of it is
            # changed (the identifier-only tier keeps its DOI-checked corrections, rule 3 of
            # the corrected list)
            steps.append(
                _step(
                    "verdict",
                    ENVELOPE_RULE,
                    f"{v.value} -> {Verdict.UNVERIFIED.value}",
                    f"read tier {tier.value}, identity fields high: {'yes' if reliable else 'no'}",
                )
            )
            v = Verdict.UNVERIFIED
            diffs = ()
            subject = None
            if best_match is not None and best_match.decision is MatchDecision.MATCH:
                best_match = None
        if (
            record.source_format is RecordSourceFormat.TEXT_REFERENCE
            and v is Verdict.VERIFIED_WITH_CORRECTIONS
        ):
            found = [
                d
                for d in diffs
                if d.field == "doi"
                and d.before is None
                and d.after
                and d.basis is DiffBasis.SEARCH_MATCH
                and other_version_doi(d.after, candidates, resolution) is not None
            ]
            if found:
                # ``verdict.text_version_search@1``: a pasted reference that prints no DOI, matched
                # by a search to a record whose DOI names one version of a work with several
                # (a Zenodo or repository version, the journal and the conference version):
                # no DOI is proposed, since which version is cited is not known; and when the
                # record also differs in another detail, it may be another version than the one
                # cited, so nothing of it is stated (UNVERIFIED)
                rest = tuple(d for d in diffs if d not in found)
                if any(d.basis is DiffBasis.SEARCH_MATCH for d in rest):
                    steps.append(
                        _step(
                            "verdict",
                            TEXT_VERSION_SEARCH_RULE,
                            f"{v.value} -> {Verdict.UNVERIFIED.value}",
                            "the matched record is one version of several and differs in "
                            + ", ".join(sorted({d.field for d in rest})),
                        )
                    )
                    v = Verdict.UNVERIFIED
                    diffs = ()
                    subject = None
                    if best_match is not None and best_match.decision is MatchDecision.MATCH:
                        best_match = None
                else:
                    steps.append(
                        _step(
                            "difference",
                            TEXT_VERSION_SEARCH_RULE,
                            "doi not proposed",
                            "one version of several",
                        )
                    )
                    diffs = rest
                    if not diffs:
                        v = Verdict.VERIFIED
        if record.source_format is RecordSourceFormat.TEXT_REFERENCE:
            # the same for a replacement DOI found by a search (a printed DOI that points
            # elsewhere): one version of several is never proposed; the verdict stands
            kept = tuple(
                d
                for d in diffs
                if not (
                    d.field == "doi"
                    and d.after
                    and d.basis is DiffBasis.SEARCH_MATCH
                    and other_version_doi(d.after, candidates, resolution) is not None
                )
            )
            if len(kept) != len(diffs):
                steps.append(
                    _step(
                        "difference", TEXT_VERSION_SEARCH_RULE, "doi not proposed", "one version of several"
                    )
                )
                diffs = kept
        if tier is not None:
            # a DOI proposed for a plain-text reference that names one version of a work with
            # several (a Zenodo version, a concept DOI, an arXiv version, a preprint or its
            # published article) may not be the version cited: it is only ever reported
            # (``verdict.version_doi@1``; the corrected list never writes it)
            for d in diffs:
                if d.field == "doi" and d.after:
                    why = other_version_doi(d.after, candidates, resolution)
                    if why is not None:
                        steps.append(
                            _step("difference", VERSION_DOI_RULE, "other_version", f"{d.after}: {why}")
                        )
        if (
            tier is not None
            and best_match is not None
            and any(d.field in _LOCATOR_DIFF_FIELDS for d in diffs)
        ):
            # the kind of the record the locators come from: a proceedings or chapter record's
            # volume is often its series' volume (``reflist.part_volume@1`` reads it)
            source = candidates.get(best_match.candidate_id)
            if source is not None:
                steps.append(
                    _step(
                        "difference",
                        RECORD_KIND_RULE,
                        source.provider_record.work_kind.value,
                        best_match.candidate_id,
                    )
                )
        report = _retraction(inp, subject, candidates)
        steps.append(
            _step("retraction", retraction_mod.RETRACTION_RULE, report.status.value, report.ambiguity or "")
        )
        return VerificationResult(
            record_id=record.record_id,
            verdict=v,
            policy_version=verdict.policy_version,
            thresholds=thresholds,
            relevance_table_version=relevance.version,
            work_kind=inp.work_kind,
            signals=signals,
            best_match=best_match,
            alternatives=_alternatives(resolution, best_match, matching, extra),
            coverage=coverage,
            field_differences=tuple(sorted(diffs, key=lambda d: (d.field, d.op.value, d.after or ""))),
            retraction=report,
            trace=tuple(steps),
            read_tier=tier,
            identity_fields_high=reliable,
        )

    best_result = None if best is None else best.result

    # row 1
    if not coverage or all(c.outcome is Outcome.UNAVAILABLE for c in coverage):
        return result(1, Verdict.NOT_CHECKED, best_match=best_result, detail="no provider answered")

    merged = _text_merged(record, resolution, candidates) if tier is not None else None
    if merged is not None:
        # the record of the reference's own identifier is another work whose title is printed
        # in the reference outside its title: two references may have been run together, and
        # the identifier may be the second one's (``verdict.text_merged@1``)
        trace.append(_step("verdict.row3", TEXT_MERGED_RULE, "no_link", merged))
        return result(11, Verdict.UNVERIFIED, best_match=None, detail="another work's title in the text")

    # row 2
    conflict = identifier_conflict(identifiers, resolution, candidates, matching)
    if conflict is not None:
        a, b, why = conflict
        return result(
            2, Verdict.IDENTIFIER_CONFLICT, best_match=best_result, extra=(a, b), detail=f"{a} vs {b}: {why}"
        )

    # row 3
    elsewhere = [a for a in resolution.assessments if a.id_candidate and a.resolves_elsewhere]
    if tier is not None:
        for elsewhere_one in elsewhere:
            unconfirmed = text_elsewhere_unconfirmed(signal_inputs, elsewhere_one.result)
            if unconfirmed is not None:
                # ``verdict.text_elsewhere_form@1``: the record of the reference's own DOI has
                # another title but is the cited work in another form (a translated title)
                trace.append(
                    _step(
                        "verdict.row3",
                        TEXT_ELSEWHERE_RULE,
                        "not_applied",
                        f"{elsewhere_one.result.candidate_id}: {unconfirmed}",
                    )
                )
    if any(s.code == "id.resolves_to_other_work" for s in signals) and elsewhere:
        # the suggested target must be unambiguous: one of several equally good records ("Editorial"
        # in the same journal and year) is not a suggestion
        target = (
            best
            if best is not None and best.result.decision is MatchDecision.MATCH and not resolution.ambiguous
            else None
        )
        extra = [a.result.candidate_id for a in elsewhere]
        return result(
            3,
            Verdict.ID_POINTS_ELSEWHERE,
            best_match=None if target is None else target.result,
            extra=extra,
            diffs=_points_elsewhere_diffs(record, elsewhere, target, candidates, inp.work_kind),
            subject=target,
            detail="identifier resolves to " + ",".join(extra),
        )

    # row 4
    if is_hybrid(signals):
        return result(4, Verdict.HYBRID_SUSPECTED, best_match=best_result, detail="hybrid predicate holds")

    # row 5
    if best is not None and best.result.decision is MatchDecision.MATCH and resolution.ambiguous:
        return result(
            5,
            Verdict.AMBIGUOUS,
            best_match=best.result,
            detail=f"margin={resolution.margin} < {matching.ambiguity_margin}",
        )

    # rows 6-8
    by_id = best is not None and best.id_candidate and best.result.decision is MatchDecision.POSSIBLE
    if by_id and best is not None:
        floor = _below_title_floor(entry, candidates[best.result.candidate_id], matching)
        if floor is not None:
            # row 8 needs the identifier record to be the cited work with some fields wrong; a
            # record whose title is another title may as well be the work an invented
            # reference borrowed its identifier from: no link, no correction.
            by_id = False
            trace.append(_step("verdict.row8", ROW8_RULE, "no_link", floor))
    linkable = True
    best_view = None if best is None else record_view(candidates[best.result.candidate_id].provider_record)
    if best is not None and best_view is not None and title_numbers_differ(entry, best_view):
        # another number of a series (issue 659 for 658, a later wave of a survey): the record
        # is a sibling of the cited work, or the entry's number is wrong; no link either way
        linkable = False
        trace.append(
            _step(
                "verdict.row8", NUMBERS_RULE, "no_link", f"{best.result.candidate_id}: title numbers differ"
            )
        )
    if (
        linkable
        and best is not None
        and not best.id_candidate
        and best_view is not None
        and locators_conflict(entry, best_view)
    ):
        # found by search with other pages and another volume or issue: a recurring item of the
        # serial (book reviews, abstracts) from another issue, not evidence about the cited one
        linkable = False
        trace.append(
            _step(
                "verdict.row8",
                LOCATORS_RULE,
                "no_link",
                f"{best.result.candidate_id}: pages and issue differ",
            )
        )
    if linkable and best is not None and not best.id_candidate:
        copy = _repository_copy(entry, candidates[best.result.candidate_id].provider_record)
        if copy is not None:
            # a repository's deposit of an article (Zenodo, an institutional archive) is another
            # deposit than the published article the entry names: no link, nothing proposed
            linkable = False
            trace.append(
                _step("verdict.row8", REPOSITORY_COPY_RULE, "no_link", f"{best.result.candidate_id}: {copy}")
            )
    if linkable and best is not None and not best.id_candidate and tier is not None:
        published = _preprint_cited_published_found(record, entry, candidates[best.result.candidate_id])
        if published is not None:
            # the reference cites a preprint (an arXiv id, a preprint server as its venue) and
            # the search found only a published version: its year, venue and DOI are not
            # corrections of the cited preprint, and the record is not presented as the cited work
            linkable = False
            trace.append(_step("verdict.row8", TEXT_PREPRINT_RULE, "no_link", published))
    if linkable and best is not None and tier is not None:
        version_doi = _text_version_doi(record, resolution, candidates)
        if version_doi is not None:
            # the reference prints a published venue, but its own DOI names a preprint of the
            # work: the DOI names another version than the one described, so the reference is not
            # presented as verified (``verdict.text_version_doi@1``)
            linkable = False
            trace.append(_step("verdict.row8", TEXT_VERSION_DOI_RULE, "no_link", version_doi))
    if linkable and best is not None:
        merged_rule = merged_versions_unconfirmed(entry, best, resolution, candidates)
        if merged_rule is not None:
            # an aggregator work that merged a preprint and its published version, with no
            # registry of record to say which version it is: no certified link
            linkable = False
            trace.append(_step("verdict.row8", merged_rule[0], "no_link", merged_rule[1]))
    if linkable and best is not None and (best.result.decision is MatchDecision.MATCH or by_id):
        members = adopted_set(best, resolution, candidates)
        found = field_differences(record, entry, members, matching, inp.venue_index)
        clash = version_conflict(record, members[0].provider_record)
        if clash is not None:
            # the identifier names the preprint, the entry a published container: which version
            # is cited is not known, so nothing of the preprint's record is proposed
            found = (Difference("version", DiffOp.CHANGE, False, None, None, members[0], (), clash),)
        trace.extend(
            _step("difference", d.defect_rule, "not_a_defect", f"{d.field} {d.op.value}: {d.not_a_defect}")
            for d in found
            if d.not_a_defect is not None
        )
        diffs = tuple(d for d in found if d.not_a_defect is None)
        basis = DiffBasis.IDENTIFIER_LOOKUP if best.id_candidate else DiffBasis.SEARCH_MATCH
        field_diffs = _to_field_diffs(record, diffs, basis)
        trace.extend(
            _step(
                "difference",
                DIFF_RULE,
                "correctable" if d.correctable else "identity",
                f"{d.field} {d.op.value}: {d.detail}"
                + ("" if d.after is not None and not d.aggregator_only else " (value withheld)"),
            )
            for d in diffs
        )
        trace.extend(
            _step(
                "difference",
                AGGREGATOR_RULE,
                "withheld",
                f"{d.field} {d.op.value}: only {d.source.candidate_id} holds the value",
            )
            for d in diffs
            if d.aggregator_only
        )
        identity = [d for d in diffs if not d.correctable]
        why_unknown = _version_unknown(record, entry, best, candidates) if identity else None
        if identity and all(d.aggregator_only for d in identity):
            # every identity-relevant difference is with an aggregator's record (a repository
            # copy, a merged work, a parsed display name): it proves nothing about the reference,
            # and a record that disagrees with it is not presented as the cited work either
            linkable = False
            trace.append(
                _step(
                    "verdict.row8",
                    AGGREGATOR_RULE,
                    "no_link",
                    ",".join(sorted({f"{d.field} {d.op.value}" for d in identity})),
                )
            )
        elif why_unknown is not None:
            # the reference names no venue and no identifier, so it may cite another version
            # of the work (a preprint under its own title); the published record's differences
            # are not shown to be defects, and it is not presented as the cited work
            linkable = False
            trace.append(_step("verdict.row8", VERSION_UNKNOWN_RULE, "no_link", why_unknown))
        elif (
            identity
            and tier is not None
            and not best.id_candidate
            and any(d.field != "doi" for d in identity)
        ):
            # a plain-text reference whose record was found by a search and differs in an
            # identity field other than the DOI (a DOI that differs from a record agreeing on
            # everything else is still charged): the record may be another work (a column of another issue, a
            # sibling) or another version, or the registry may be wrong; a reading of pasted
            # text cannot tell, so no difference is charged and nothing is linked
            # (``verdict.text_search_identity@1``)
            linkable = False
            trace.append(
                _step(
                    "verdict.row8",
                    TEXT_SEARCH_IDENTITY_RULE,
                    "no_link",
                    f"{best.result.candidate_id}: "
                    + ",".join(sorted({d.field for d in identity if not d.aggregator_only} or {"venue"})),
                )
            )
        elif (
            identity
            and record.source_format is RecordSourceFormat.TEXT_REFERENCE
            and all(d.field == "author" for d in identity)
            and _record_authors_subset(entry, [record_view(c.provider_record) for c in members])
        ):
            linkable = False
            trace.append(
                _step("verdict.row8", AUTHOR_SUBSET_RULE, "no_link", f"{best.result.candidate_id}: author")
            )
        elif (
            identity
            and record.source_format is RecordSourceFormat.TEXT_REFERENCE
            and (unconfirmed := text_identity_unconfirmed(record, entry, identity, members, inp.venue_index))
            is not None
        ):
            # ``verdict.text_cross_check@1``: no identity difference of a reference read from
            # plain text is confirmed by something independent of the one comparison that found it
            # (a name in another of its forms, an abbreviated venue, a registry fault, a venue
            # reading that ran over a field boundary): the reference is not charged, and the record
            # is not presented as the cited work
            linkable = False
            trace.append(
                _step(
                    "verdict.row8", CROSS_CHECK_RULE, "no_link", f"{best.result.candidate_id}: {unconfirmed}"
                )
            )
        elif identity:
            return result(
                8,
                Verdict.METADATA_MISMATCH,
                best_match=best.result,
                diffs=field_diffs,
                subject=best,
                detail="identity-relevant: "
                + ",".join(sorted({d.field for d in identity if not d.aggregator_only})),
            )
        elif (
            best.result.decision is MatchDecision.MATCH
            and record.source_format is RecordSourceFormat.TEXT_REFERENCE
            and any(
                d.field == "title"
                and part_numbers_differ(
                    d.before, d.after if d.after is not None else d.record_value, both=True
                )
                for d in diffs
            )
        ):
            # ``verdict.text_other_part@1``: the record's title is the printed title with another
            # part number (``Part I`` for a printed ``Part II``): the record is another part of
            # the series, so it is neither presented as the cited work nor used to correct it
            linkable = False
            trace.append(
                _step("verdict.row6", TEXT_OTHER_PART_RULE, "no_link", f"{best.result.candidate_id}: title")
            )
        elif best.result.decision is MatchDecision.MATCH and _venue_unconfirmed(
            record, members, found, resolution
        ):
            # the printed venue names another venue than every record of the matched work, and
            # no full venue name is there to propose: the reference may combine this work with
            # another one's venue, so it is not confirmed and nothing is linked or corrected
            linkable = False
            trace.append(
                _step("verdict.row6", VENUE_UNCONFIRMED_RULE, "no_link", f"{best.result.candidate_id}: venue")
            )
        elif best.result.decision is MatchDecision.MATCH:
            if (
                field_diffs
                and record.source_format is RecordSourceFormat.TEXT_REFERENCE
                and all(d.field == "title" and d.detail == "subtitle missing" for d in diffs)
            ):
                # ``verdict.text_subtitle@1``: the registry title only adds words after the
                # printed title (a subtitle, a section label, a running head); a pasted
                # reference that prints the main title is not wrong
                trace.append(_step("difference", TEXT_SUBTITLE_RULE, "not_a_defect", "title: subtitle only"))
                return result(
                    6, Verdict.VERIFIED, best_match=best.result, subject=best, detail="subtitle only"
                )
            if not field_diffs:
                return result(
                    6,
                    Verdict.VERIFIED,
                    best_match=best.result,
                    subject=best,
                    detail="no field differences" if not diffs else "differences withheld",
                )
            return result(
                7, Verdict.VERIFIED_WITH_CORRECTIONS, best_match=best.result, diffs=field_diffs, subject=best
            )

    if not linkable:
        # the matched sibling stays among the alternatives; no candidate is presented as the
        # cited work
        best_result = None

    # row 9
    required = required_reachable(inp.work_kind, relevance, min_reachable)
    unchecked = [c for c in checks if not c.checked]
    if not any_match and (len(reachable) < required or unchecked):
        why = (
            f"reachable {len(reachable)} < {required}"
            if len(reachable) < required
            else "identifier not checked: " + ",".join(c.identifier.key for c in unchecked)
        )
        return result(9, Verdict.UNRESOLVED, best_match=best_result, detail=why)

    # row 10
    same_work = (
        _same_work_under_another_title(entry, candidates.values())
        if record.source_format is RecordSourceFormat.TEXT_REFERENCE
        else None
    )
    script = (
        _title_not_in_latin_script(_entry_raw(record, "title"))
        if record.source_format is RecordSourceFormat.TEXT_REFERENCE
        else None
    )
    if same_work is not None:
        # ``verdict.text_fabrication_basis@1``: a registry work has the reference's authors,
        # year, volume and first page; only its title differs (a translated or retitled work),
        # so the title search finding nothing is no evidence that the work does not exist
        trace.append(_step("verdict.row10", TEXT_FABRICATION_BASIS_RULE, "not_applied", same_work))
    elif script is not None and _fabrication_allowed(resolution, reachable, signals, verdict, min_reachable):
        # ``verdict.text_fabrication_script@1``: the printed title is written in a script other
        # than Latin; registries often hold such a work only under its English or transliterated
        # title, which a search by the printed title cannot find, so finding nothing is no
        # evidence that the work does not exist
        trace.append(_step("verdict.row10", TEXT_FABRICATION_SCRIPT_RULE, "not_applied", script))
    elif _fabrication_allowed(resolution, reachable, signals, verdict, min_reachable):
        return result(
            10, Verdict.LIKELY_FABRICATED, best_match=best_result, detail="section 7.2 (a)-(f) hold"
        )

    # row 11
    return result(11, Verdict.UNVERIFIED, best_match=best_result, detail="otherwise")


def _capped_by_envelope(v: Verdict, tier: ReadTier) -> bool:
    """A verdict a plain-text reference without ``identity_fields_high`` may not receive
    (VERIFICATION_PROTOCOL.md section 7.3): the accusing verdicts, ``METADATA_MISMATCH`` (an
    identity difference with a reading that may be wrong) and, for a ``readable`` reference,
    ``VERIFIED_WITH_CORRECTIONS`` (its corrections would rest on that reading)."""
    if v in ACCUSING_VERDICTS or v is Verdict.METADATA_MISMATCH:
        return True
    return v is Verdict.VERIFIED_WITH_CORRECTIONS and tier is ReadTier.READABLE


VERSION_DOI_RULE: Final = "verdict.version_doi@1"
_ARXIV_VERSION_DOI_RE: Final = re.compile(r"v[0-9]+$")
#: Relation types that say a record is one version of a work with several. ``location`` (the
#: OpenAlex locations of one work) is not one: every article has locations.
_OTHER_VERSION_TYPES: Final = VERSION_RELATION_TYPES - {"location"}


def other_version_doi(doi: str, candidates: Mapping[str, Candidate], resolution: Resolution) -> str | None:
    """Why ``doi`` may name another version of the work than the one cited, or ``None``
    (``verdict.version_doi@1``): an arXiv DOI with a version suffix; a record of ``doi`` among the
    candidates that declares a version relation (DataCite ``IsVersionOf``, ``HasVersion``,
    ``IsNewVersionOf``, ``IsPreviousVersionOf``, a concept DOI's versions, Crossref
    ``is-preprint-of``, ``has-preprint``, ...) or is a preprint; or a cluster of ``doi`` that the
    resolution found version-related to another cluster."""
    key = doi.strip().casefold()
    if key.startswith(ARXIV_DOI_PREFIX) and _ARXIV_VERSION_DOI_RE.search(key):
        return "arXiv version DOI"
    clusters: set[str] = set()
    for cid in sorted(candidates):
        c = candidates[cid]
        r = c.provider_record
        if (r.identifiers.doi or "").casefold() != key:
            continue
        clusters.add(c.work_cluster_id)
        types = sorted({rel.type for rel in r.relations if rel.type in _OTHER_VERSION_TYPES})
        if types:
            return f"{cid}: {','.join(types)}"
        if r.work_kind is WorkKind.PREPRINT:
            return f"{cid}: preprint"
    for a, b in resolution.version_related_pairs:
        if a in clusters or b in clusters:
            return f"{a} and {b} are versions of one work"
    return None


def _venue_names(members: Sequence[Candidate], venue_index: VenueIndex | None) -> list[str]:
    """Every name the adopted records give the work's venue: their containers, short titles and
    the titles the shipped venue lists hold for their ISSNs."""
    names: list[str] = []
    for c in members:
        r = c.provider_record
        if r.container_title:
            names.append(r.container_title)
        names.extend(r.short_container_titles)
        if venue_index is not None:
            for issn in r.identifiers.issn:
                names.extend(venue_index.titles_for_issn(issn))
    return list(dict.fromkeys(names))


#: A year difference beyond this many years is not taken as a misprint of the year.
_YEAR_FAULT_DISTANCE: Final = 30


def _locators_agree(entry: WorkView, r: ProviderRecord) -> bool:
    """The reference's year, volume and first page are all printed and all equal the record's."""
    year = _year_of(r)
    if year is None or year not in entry.years:
        return False
    if not entry.volume or not r.volume or _norm_number(entry.volume) != _norm_number(r.volume):
        return False
    mine = entry.pages.segments[0].first if entry.pages is not None and entry.pages.segments else None
    theirs = parse_pages(r.pages).segments
    return bool(mine) and bool(theirs) and _norm_number(mine) == _norm_number(theirs[0].first)


def _identity_unconfirmed(
    record: BibRecord,
    entry: WorkView,
    d: Difference,
    members: Sequence[Candidate],
    venue_index: VenueIndex | None,
) -> str | None:
    """Why one identity difference of a plain-text reference is not confirmed independently
    (:mod:`citeproof.core.verdict.crosscheck`), or ``None`` when it is."""
    if d.field in ("journal", "booktitle", "journaltitle"):
        printed = _entry_raw(record, d.field)
        if printed is None:
            return None
        irregular = container_start_irregular(printed)
        if irregular is not None:
            return f"{d.field}: {irregular}"
        names = _venue_names(members, venue_index)
        listed = venue_index.full_titles_of(printed) if venue_index is not None else ()
        if venue_consistent(printed, names) or any(venue_consistent(full, names) for full in listed):
            return f"{d.field}: the printed venue abbreviates a name of the record's venue"
        if venue_place_tail(printed, names):
            return f"{d.field}: the printed venue abbreviates the record's venue, then a place or series word"
        source = d.source.provider_record
        if (
            source.work_kind in (WorkKind.PROCEEDINGS_ARTICLE, WorkKind.BOOK_CHAPTER)
            and d.field == "booktitle"
        ):
            # ``verdict.part_container@1``: the record of a part often names only the series
            # (``Lecture Notes in ...``) or another form of the book as its container
            return f"{d.field}: the record of a part may name its series, not its book"
        return None
    if d.field == "year":
        printed_years, record_year = entry.years, _year_of(d.source.provider_record)
        if (
            printed_years
            and record_year is not None
            and min(abs(y - record_year) for y in printed_years) > _YEAR_FAULT_DISTANCE
        ):
            # ``verdict.year_fault@1``: a date this far from the printed one is a registry
            # placeholder (``1900``) or a reprint's date more often than a misprint
            return "year: the record's year is too far from the printed one to be a misprint"
        return None
    if d.field == "author":
        people = d.source.provider_record.authors
        irregular = record_names_irregular(people)
        if irregular is not None:
            return f"author: {irregular}"
        why = author_difference_unconfirmed(entry.authors, people)
        return None if why is None else f"author: {why}"
    if d.field == "title" and title_repeats_itself(d.record_value):
        return "title: the record's title repeats itself"
    if d.field == "title" and titles_differ_only_in_form(_entry_raw(record, "title"), d.record_value):
        return "title: the titles differ only in spacing, punctuation or short words"
    if d.field == "title" and _titles_differ_in_part_number(_entry_raw(record, "title"), d.record_value):
        return "title: the titles differ only in a part number"
    return None


def text_identity_unconfirmed(
    record: BibRecord,
    entry: WorkView,
    identity: Sequence[Difference],
    members: Sequence[Candidate],
    venue_index: VenueIndex | None,
) -> str | None:
    """``verdict.text_cross_check@1``: why none of the identity differences of a plain-text
    reference is confirmed independently, or ``None`` when one is (it is then charged)."""
    why: list[str] = []
    for d in identity:
        if d.aggregator_only:
            continue
        reason = _identity_unconfirmed(record, entry, d, members, venue_index)
        if reason is None:
            return None
        why.append(reason)
    return "; ".join(why) if why else None


TEXT_BASIS_RULE: Final = "verdict.text_basis@1"
TEXT_SEARCH_IDENTITY_RULE: Final = "verdict.text_search_identity@1"
#: Fields of a plain-text reference an accusing verdict or ``METADATA_MISMATCH`` may rest on: the
#: identity fields, the identifier and every venue and locator field (hybrid predicate H1 uses
#: year, venue and pages; an identity difference can be in any of them).
TEXT_BASIS_FIELDS: Final = (
    "author",
    "booktitle",
    "doi",
    "editor",
    "journal",
    "number",
    "pages",
    "title",
    "volume",
    "year",
)
#: Fewest words of two or more letters a title read from plain text needs before the reference
#: can be accused: a one-word title ("Danny") is as likely a name, a nickname or a heading read
#: as the title as it is the title.
TEXT_BASIS_MIN_TITLE_WORDS: Final = 2
_TITLE_WORD_RE: Final = re.compile(r"[^\W\d_]{2,}")


def text_basis_unreliable(record: BibRecord) -> str | None:
    """Why a plain-text reference read ``readable`` with ``identity_fields_high`` may still not be
    accused or charged with an identity difference (``verdict.text_basis@1``), or ``None``:

    * the reference carries a reason of
      :data:`~citeproof.core.refparse.reasons.READING_ENTRY_REASONS`;
    * a field of :data:`TEXT_BASIS_FIELDS` that was read is below HIGH or carries a reason of
      :data:`~citeproof.core.refparse.reasons.READING_UNRELIABLE_REASONS`;
    * the venue starts like text of another field (a lone part numeral, a part label, ``In``
      or a person's name: :func:`~citeproof.core.verdict.crosscheck.irregular_venue_reading`),
      so the reading crossed a field boundary;
    * the title has fewer than :data:`TEXT_BASIS_MIN_TITLE_WORDS` words.
    """
    entry_codes = READING_ENTRY_REASONS & set(record.uncertainty.reasons)
    if entry_codes:
        return "reference: " + ",".join(sorted(entry_codes))
    irregular = irregular_venue_reading(record)
    if irregular is not None:
        return irregular
    fields = record.effective_fields()
    for name in TEXT_BASIS_FIELDS:
        fv = fields.get(name)
        if fv is None or not (fv.value or fv.raw):
            continue
        if fv.uncertainty.confidence.rank < Confidence.HIGH.rank:
            return f"{name}: confidence {fv.uncertainty.confidence.value}"
        codes = READING_UNRELIABLE_REASONS & set(fv.uncertainty.reasons)
        if codes:
            return f"{name}: " + ",".join(sorted(codes))
    title = fields.get("title")
    text = (title.value or title.raw or "") if title is not None else ""
    if len(_TITLE_WORD_RE.findall(text)) < TEXT_BASIS_MIN_TITLE_WORDS:
        return "title: fewer than two words"
    return None


def identity_fields_high(record: BibRecord) -> bool:
    """A plain-text reference whose identity fields were read reliably: tier ``readable``,
    title, author and year present at HIGH or above, and no reason code of
    :data:`~citeproof.core.refparse.reasons.IDENTITY_UNRELIABLE_REASONS` on the entry or on
    those fields (VERIFICATION_PROTOCOL.md section 7.3)."""
    if record.read_tier is not ReadTier.READABLE:
        return False
    if record.uncertainty.confidence.rank < Confidence.HIGH.rank:
        return False
    if IDENTITY_UNRELIABLE_REASONS & set(record.uncertainty.reasons):
        return False
    fields = record.effective_fields()
    for name in ("title", "author", "year"):
        fv = fields.get(name)
        if fv is None or not (fv.value or fv.raw):
            return False
        if fv.uncertainty.confidence.rank < Confidence.HIGH.rank:
            return False
        if IDENTITY_UNRELIABLE_REASONS & set(fv.uncertainty.reasons):
            return False
    return True


def _not_read(
    inp: VerdictInputs, verdict: VerdictConfig, relevance: ProviderRelevanceTable
) -> VerificationResult:
    """An unreadable plain-text reference: NOT_CHECKED, nothing looked up; one coverage row per
    registry relevant to its work kind, ``unavailable(input_unreadable)``."""
    coverage = tuple(
        ProviderCoverage(
            provider=p,
            role=ProviderRole.SEARCH_REGISTRY,
            relevant_to_work_kind=True,
            outcome=Outcome.UNAVAILABLE,
            unavailable_reason=UnavailableReason.INPUT_UNREADABLE,
            requests=0,
        )
        for p in relevance.relevant[inp.work_kind]
    )
    steps = (
        _step("verdict", ENVELOPE_RULE, Verdict.NOT_CHECKED.value, "read tier unreadable: not looked up"),
        _step("verdict", POLICY_RULE, f"row 1: {Verdict.NOT_CHECKED.value}", "the reference was not read"),
    )
    return VerificationResult(
        record_id=inp.record.record_id,
        verdict=Verdict.NOT_CHECKED,
        policy_version=verdict.policy_version,
        thresholds=VerdictThresholds(
            min_strong_signal_groups=verdict.min_strong_signal_groups,
            min_reachable_providers=verdict.min_reachable_providers_for_fabrication,
        ),
        relevance_table_version=relevance.version,
        work_kind=inp.work_kind,
        coverage=coverage,
        trace=steps,
        read_tier=ReadTier.UNREADABLE,
        identity_fields_high=False,
    )


TEXT_FABRICATION_BASIS_RULE: Final = "verdict.text_fabrication_basis@1"
TEXT_FABRICATION_SCRIPT_RULE: Final = "verdict.text_fabrication_script@1"
#: The trace step that names the kind of the record a plain-text reference's locators are
#: compared with (``verdict.record_kind@1``).
RECORD_KIND_RULE: Final = "verdict.record_kind@1"
_LOCATOR_DIFF_FIELDS: Final = frozenset({"volume", "number", "pages"})


#: Letter groups of the usual romanisations of Cyrillic and Chinese that English words almost
#: never hold: ``zh``, ``kh``, ``shch``, ``yy``, and a word ending in ``yj``, ``ij``, ``oj`` or
#: ``yi`` (``Uderzhanie``, ``torfyanykh``, ``Zapadnoj``).
_ROMANISED_WORD_RE: Final = re.compile(r"zh|kh|shch|yy|(?:yj|ij|oj|yi)$")
#: Words with such groups a title needs to count as transliterated.
_ROMANISED_WORDS_MIN: Final = 2


def _title_not_in_latin_script(title: str | None) -> str | None:
    """Why a printed title cannot be searched for in the registries' usual (English or
    transliterated) form, or ``None``: more than half of its letters are of a script other than
    Latin (Cyrillic, Greek, Chinese, Arabic, ...), or two or more of its words carry letter
    groups of a romanisation of such a script (a transliterated original-language title, while
    the registries hold the English one)."""
    if not title:
        return None
    letters = [ch for ch in title if ch.isalpha()]
    other = [ch for ch in letters if not unicodedata.name(ch, "").startswith("LATIN")]
    if letters and 2 * len(other) > len(letters):
        return "the printed title is not written in the Latin script"
    marked = [w for w in re.findall(r"[a-z]+", anyascii(title).casefold()) if _ROMANISED_WORD_RE.search(w)]
    if len(set(marked)) >= _ROMANISED_WORDS_MIN:
        return (
            "the printed title is transliterated from another script ("
            + ", ".join(sorted(set(marked))[:3])
            + ")"
        )
    return None


def _same_work_under_another_title(entry: WorkView, candidates: Iterable[Candidate]) -> str | None:
    """A candidate that agrees with a plain-text reference on every printed author (in order),
    the year, the volume and the first page, whatever its title: the id of that candidate, or
    ``None``."""
    if not entry.authors:
        return None
    for c in candidates:
        r = c.provider_record
        if r.authors and authors_near_in_order(entry.authors, r.authors) and _locators_agree(entry, r):
            return f"{c.candidate_id}: authors, year, volume and first page agree"
    return None


def _fabrication_allowed(
    resolution: Resolution,
    reachable: Sequence[str],
    signals: Sequence[Signal],
    verdict: VerdictConfig,
    min_reachable: int,
) -> bool:
    """Section 7.2 conditions (a), (c), (e) and (f); (b) is guaranteed by row 9, (d) by the
    caller always recording the relevance table version."""
    if not verdict.allow_likely_fabricated:
        return False
    blocking = (MatchDecision.MATCH, MatchDecision.POSSIBLE, MatchDecision.ABSTAIN)
    if any(a.result.decision in blocking for a in resolution.assessments):
        return False
    if len(reachable) < min_reachable:
        return False
    groups = set(strong_groups(signals))
    if len(groups) < verdict.min_strong_signal_groups:
        return False
    return bool(groups - {IndependenceGroup.SEARCH})


def _registry_inconsistencies(
    identifiers: Sequence[EntryIdentifier], ra: Sequence[RaReading], lookups: Sequence[LookupResult]
) -> list[TraceStep]:
    """Section 6: a registry 404 for a DOI that doi.org/ra lists as registered is a trace step,
    never a signal."""
    out: list[TraceStep] = []
    for ident in identifiers:
        if ident.type is not IdentifierType.DOI:
            continue
        for reading in ident.readings:
            registered = any(a.doi == reading and a.outcome is Outcome.FOUND for a in ra)
            if not registered:
                continue
            for lk in lookups:
                q = lk.query.identifier
                if (
                    lk.provider in _DOI_REGISTRIES
                    and lk.query.mode is not RetrievalMode.SEARCH
                    and q is not None
                    and q.value == reading
                    and lk.outcome is Outcome.NOT_FOUND
                ):
                    out.append(
                        _step(
                            "identifier.doi.registry_inconsistent",
                            "verdict.identifier_check@1",
                            lk.provider,
                            f"{reading} registered at doi.org/ra but not found at {lk.provider}",
                        )
                    )
    return out
