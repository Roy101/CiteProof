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
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Final, Protocol

from anyascii import anyascii

from citeproof.config.models import MatchingConfig, VerdictConfig
from citeproof.core.matching.comparators import (
    UNCERTAIN,
    WorkView,
    compare_authors,
    compare_pages,
    compare_venue,
    entry_view,
    family_overlap,
    identifier_key,
    record_view,
    title_similarity,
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
from citeproof.core.matching.resolver import CandidateAssessment, Resolution, candidate_sort_key
from citeproof.core.normalize.identifiers import ARXIV_DOI_PREFIX
from citeproof.core.normalize.titles import (
    TitleSource,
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
)
from citeproof.core.verdict import retraction as retraction_mod
from citeproof.core.verdict.signals import (
    EntryIdentifier,
    RaReading,
    SignalInputs,
    build_coverage,
    check_identifiers,
    entry_identifiers,
    extract_signals,
    required_reachable,
    strong_groups,
)
from citeproof.model.correction import FieldDiff, lineage_of
from citeproof.model.enums import (
    DiffBasis,
    DiffOp,
    IdentifierType,
    IndependenceGroup,
    MatchDecision,
    Outcome,
    ProviderRole,
    RecordSourceFormat,
    RetrievalMode,
    Verdict,
    WorkKind,
)
from citeproof.model.evidence import Evidence
from citeproof.model.matching import Candidate, MatchResult, TraceStep
from citeproof.model.provider import LookupResult, ProviderRecord
from citeproof.model.record import BibRecord
from citeproof.model.verdict import (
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
    "LOCATORS_RULE",
    "NUMBERS_RULE",
    "POLICY_RULE",
    "RENDERED_RULE",
    "ROW8_RULE",
    "SHORT_VENUE_PROVIDERS",
    "VERSION_UNKNOWN_RULE",
    "Difference",
    "VerdictInputs",
    "adopted_set",
    "authority_order",
    "decide",
    "field_differences",
    "identifier_conflict",
    "is_hybrid",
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
AGGREGATOR_PROVIDERS: Final = frozenset({"openalex", "semanticscholar"})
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
    if a.author_families and b.author_families and family_overlap(a.author_families, b.author_families) == 0:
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
        elif entry.title_keys[0] not in _full_title_keys(members) and not _spacing_only(
            record, members, entry.title_keys[0]
        ):
            main_key = normalize_title(main_title(text), TitleSource.PLAIN).key
            rest = text.split(":", 1)[1] if ":" in text else ""
            sub_tokens = normalize_title(rest, TitleSource.PLAIN).key.split() if rest else []
            subtitle_only = (
                main_key == entry.title_keys[0] and len(sub_tokens) >= 1 and len(main_key.split()) >= 4
            )
            entity_only = _entity_only(_entry_raw(record, "title"), _full_title_keys(members))
            punctuation_only = _punctuation_only(record, members)
            add(
                "title",
                DiffOp.CHANGE,
                subtitle_only or entity_only or math or punctuation_only,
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
                        else ("punctuation differs" if punctuation_only else "title differs")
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
            if _entry_raw(record, "author") is None:
                add("author", DiffOp.ADD, True, None, src, text, _person_text, "author missing", agg)
        # ``uncertain``: a group's name against its members (authors.corporate_vs_persons@1)
        # is no difference to correct
        elif not any(
            compare_authors(entry, v)[0] in ("all_family", UNCERTAIN) for v in views if v.author_families
        ) and not _book_order_unconfirmed(entry, members, views):
            add(
                "author",
                DiffOp.CHANGE,
                False,
                _entry_raw(record, "author"),
                src,
                text,
                _person_text,
                "family names differ",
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
    source = (
        TitleSource.PLAIN if record.source_format is RecordSourceFormat.PDF_REFERENCE else TitleSource.LATEX
    )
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
    source = (
        TitleSource.PLAIN if record.source_format is RecordSourceFormat.PDF_REFERENCE else TitleSource.LATEX
    )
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
      inside a DOI may add one);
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
    source = TitleSource.PLAIN if pdf else TitleSource.LATEX
    fv = record.effective_fields().get(d.field)
    entry_value = None if fv is None else (fv.value if fv.value is not None else fv.raw)

    def no_defect(why: str) -> Difference:
        return replace(d, not_a_defect=why, defect_rule=READING_RULE)

    if d.field == "doi" and (
        pdf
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


VENUE_FORM_RULE: Final = "venue.written_form@2"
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
      for "Eurosurveillance").

    A word added or dropped ("Nature" for "Nature Communications") is not a written form."""
    mine, theirs = _venue_tokens(entry_venue), _venue_tokens(record_venue)
    if not mine or not theirs:
        return False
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
        if any(_norm(get(c.provider_record)) == _norm(value) for c in members if get(c.provider_record)):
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
        if not (member_dois & set(entry.dois)):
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
        text = None if fv is None else (fv.value or fv.raw)
        if text and text.strip() and not is_preprint_venue(text, TitleSource.PLAIN):
            return f"the record is a preprint; the entry names the container {name}"
    return None


MERGED_VERSIONS_RULE: Final = "verdict.merged_versions@1"
#: OpenAlex flag: the work held a preprint DOI and a published version (provider mapping).
MERGED_VERSIONS_FLAG: Final = "openalex.preprint_doi_moved"


def _merged_versions_only(members: Sequence[Candidate]) -> str | None:
    """``verdict.merged_versions@1``: every record of the matched work is an aggregator's, and
    one of them merged a preprint with its published version (``openalex.preprint_doi_moved``).
    Which version such a record describes is not known, so it is not certified as the cited
    work; a registry of record (Crossref, DataCite, DBLP, arXiv) in the work confirms it."""
    if not members or any(not _is_aggregator(c) for c in members):
        return None
    merged = sorted(c.candidate_id for c in members if MERGED_VERSIONS_FLAG in c.provider_record.flags)
    return None if not merged else f"{','.join(merged)}: a preprint and its published version merged"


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
    """Apply the decision table to one entry (see the module docstring)."""
    record = inp.record
    entry = inp.entry if inp.entry is not None else entry_view(record, inp.work_kind)
    resolution = inp.resolution
    candidates = {c.candidate_id: c for c in inp.candidates if c.record_id == record.record_id}
    coverage = build_coverage(inp.lookups, inp.work_kind, relevance, inp.roles, inp.ra)
    identifiers = entry_identifiers(record, entry)
    checks = check_identifiers(identifiers, inp.lookups, inp.evidence, inp.ra)
    min_reachable = verdict.min_reachable_providers_for_fabrication
    signals = extract_signals(
        SignalInputs(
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
    )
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
        )

    best_result = None if best is None else best.result

    # row 1
    if not coverage or all(c.outcome is Outcome.UNAVAILABLE for c in coverage):
        return result(1, Verdict.NOT_CHECKED, best_match=best_result, detail="no provider answered")

    # row 2
    conflict = identifier_conflict(identifiers, resolution, candidates, matching)
    if conflict is not None:
        a, b, why = conflict
        return result(
            2, Verdict.IDENTIFIER_CONFLICT, best_match=best_result, extra=(a, b), detail=f"{a} vs {b}: {why}"
        )

    # row 3
    elsewhere = [a for a in resolution.assessments if a.id_candidate and a.resolves_elsewhere]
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
    if linkable and best is not None and not best.id_candidate:
        merged = _merged_versions_only(adopted_set(best, resolution, candidates))
        if merged is not None:
            # an aggregator work that merged a preprint and its published version, with no
            # registry of record to say which version it is: no certified link
            linkable = False
            trace.append(_step("verdict.row8", MERGED_VERSIONS_RULE, "no_link", merged))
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
    if _fabrication_allowed(resolution, reachable, signals, verdict, min_reachable):
        return result(
            10, Verdict.LIKELY_FABRICATED, best_match=best_result, detail="section 7.2 (a)-(f) hold"
        )

    # row 11
    return result(11, Verdict.UNVERIFIED, best_match=best_result, detail="otherwise")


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
