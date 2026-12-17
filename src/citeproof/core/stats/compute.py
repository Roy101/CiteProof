"""Compute :class:`MetricValue` objects over original entries and unique publications.

Implements the normative catalogue of docs/STATISTICS.md: the populations of section 2.1
(rendering projection, duplicate collapse), the subject partition and missing-data policy of
section 2.3, stratification (section 2.4), the presence predicates (section 2.5), the shared
derivations of section 3 (counted citations, name folding, self-citation matching, venue keys,
required-field table, DOI presence) and the 23 metrics of section 5.

Arithmetic is exact: numerators and denominators are integers and a ratio's value is
:func:`citeproof.model.metrics.ratio_value` (6 dp, ROUND_HALF_EVEN). No metric combines,
weights or averages other metrics. Everything here is a pure function of its inputs; output
order is the result sort key ``(key, population, stratum)``.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal

from citeproof.core.diagnostics import diagnostic
from citeproof.core.normalize.identifiers import normalize_doi
from citeproof.core.normalize.titles import TitleSource
from citeproof.core.normalize.venues import VenueIndex, venue_key
from citeproof.core.rules.checks.bibtex import required_for
from citeproof.errors import InternalError
from citeproof.model.citation import CitationOccurrence
from citeproof.model.document import InputArtifact
from citeproof.model.enums import (
    BaselineState,
    CitationVia,
    Confidence,
    InputFormat,
    InputRole,
    Population,
    RenderStatus,
    RuleCategory,
    Severity,
    TriState,
    UnavailableReason,
    Verdict,
)
from citeproof.model.fields import Diagnostic, FieldValue
from citeproof.model.links import RecordLink
from citeproof.model.manifest import RESULT_SORT_KEYS, AnalysisResult
from citeproof.model.metrics import MetricDefinition, MetricValue, ratio_value
from citeproof.model.person import Person
from citeproof.model.record import BibRecord, record_sort_key
from citeproof.model.verdict import VerificationResult

__all__ = [
    "COUNTING_ORDER",
    "DOI_TYPES",
    "PUBLISHER_TYPES",
    "SUPPORTED_POPULATIONS",
    "Backend",
    "Populations",
    "StatsInput",
    "StatsOutput",
    "Subject",
    "author_bucket",
    "build_populations",
    "citation_data_available",
    "compute_metrics",
    "counted_occurrences",
    "counting_source",
    "family_key",
    "fold",
    "has_doi",
    "initials",
    "match_person",
    "presence",
    "projection",
    "self_citation",
    "venue_bucket",
]

Backend = Literal["bibtex", "biber", "unknown"]
Presence = Literal["present", "undetermined", "absent"]

E: Final = Population.ORIGINAL_ENTRIES
U: Final = Population.UNIQUE_PUBLICATIONS

#: Section 3.1: the counting source is the first class with at least one occurrence.
COUNTING_ORDER: Final[tuple[CitationVia, ...]] = (
    CitationVia.LATEX_COMMAND,
    CitationVia.HYPERREF_LINK,
    CitationVia.PDF_TEXT,
    CitationVia.AUX,
    CitationVia.BCF,
)

#: Section 5.15: entry types that are normally DOI-registered.
DOI_TYPES: Final[frozenset[str]] = frozenset({"article", "inproceedings", "incollection", "inbook", "book"})

#: Section 5.9: entry types whose data model has a ``publisher`` field.
PUBLISHER_TYPES: Final[frozenset[str]] = frozenset(
    {
        "book",
        "inbook",
        "incollection",
        "proceedings",
        "inproceedings",
        "mvbook",
        "bookinbook",
        "collection",
        "mvcollection",
        "mvproceedings",
        "reference",
        "manual",
    }
)

#: Section 3.4: container field(s) per entry type, in precedence order.
_CONTAINER_FIELDS: Final[Mapping[str, tuple[str, ...]]] = {
    "article": ("journaltitle", "journal"),
    "inproceedings": ("booktitle",),
    "incollection": ("booktitle",),
    "inbook": ("booktitle",),
}
_ANY_CONTAINER: Final[tuple[str, ...]] = ("journaltitle", "journal", "booktitle")
_EPRINT_FIELDS: Final[tuple[str, ...]] = ("eprinttype", "archiveprefix")

_VERIFIED: Final[frozenset[Verdict]] = frozenset({Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS})
_STYLE_ENGINE_UNAVAILABLE: Final = "CP-STYLE-004"
_EVALUATED_RENDERS: Final[frozenset[RenderStatus]] = frozenset(
    {RenderStatus.OK, RenderStatus.OK_WITH_WARNINGS, RenderStatus.ERROR}
)
_CONFIDENCE_RANK: Final[Mapping[Confidence, int]] = {
    Confidence.UNKNOWN: 0,
    Confidence.LOW: 1,
    Confidence.MEDIUM: 2,
    Confidence.HIGH: 3,
    Confidence.EXACT: 4,
}
_INITIAL_SEPARATORS: Final[str] = ".-"

#: Populations each metric supports (docs/STATISTICS.md section 4).
SUPPORTED_POPULATIONS: Final[Mapping[str, tuple[Population, ...]]] = {
    "bibliography_size": (E,),
    "unique_publications": (U,),
    "duplicate_groups": (E,),
    "duplicate_rate": (E,),
    "related_link_count": (E,),
    "year_distribution": (E, U),
    "type_distribution": (E, U),
    "venue_distribution": (E, U),
    "publisher_distribution": (E, U),
    "author_distribution": (E, U),
    "citation_occurrence_count": (E,),
    "citation_frequency": (E, U),
    "cited_entry_ratio": (E, U),
    "self_citation_ratio": (E, U),
    "doi_coverage": (E, U),
    "field_completeness": (E, U),
    "entry_completeness": (E, U),
    "verdict_distribution": (E, U),
    "verified_ratio": (E, U),
    "provider_outcome_distribution": (E,),
    "retraction_status_distribution": (E, U),
    "style_violation_count": (E,),
    "style_violation_rate": (E,),
}


# ============================================================================ inputs and outputs
@dataclass(frozen=True, slots=True)
class StatsInput:
    """Everything the metrics read.

    ``artifacts`` decide whether citation data is available (section 3.1); without any, the
    presence of citation occurrences decides. ``manuscript_authors`` are
    ``Document.manuscript_authors``. ``backend`` selects the required-field table (section
    3.5). ``duplicates_run`` is false when the duplicate stage did not run (diagnostic
    ``stats.duplicates_not_run``). ``style_rules`` maps the id of every loaded rule of category
    ``style`` to its scope (``entry``, ``citation``, ``document``). ``venue_index`` is the
    packaged abbreviation index used by the venue key; without it abbreviations stay as
    written."""

    result: AnalysisResult
    artifacts: tuple[InputArtifact, ...] = ()
    manuscript_authors: tuple[Person, ...] = ()
    backend: Backend = "unknown"
    duplicates_run: bool = True
    style_rules: Mapping[str, str] = field(default_factory=dict)
    venue_index: VenueIndex | None = None


@dataclass(frozen=True, slots=True)
class StatsOutput:
    metrics: tuple[MetricValue, ...]
    diagnostics: tuple[Diagnostic, ...] = ()


# ============================================================================ populations (2.1)
def projection(records: Sequence[BibRecord], links: Sequence[RecordLink]) -> dict[str, str]:
    """The rendering projection: record id -> the record it is a rendering of.

    A record that is the right side of one or more links projects to the projection of its
    left sides when they all project to the same record (a PDF reference linked both to a
    ``.bib`` entry and to that entry's ``.bbl`` item renders the entry); a record without a
    link, or whose left sides project to different records (an ambiguous alignment), projects
    to itself. A cycle is an :class:`InternalError`."""
    ids = {r.record_id for r in records}
    lefts: dict[str, set[str]] = {}
    for link in links:
        if link.left_record_id in ids:
            lefts.setdefault(link.right_record_id, set()).add(link.left_record_id)
    out: dict[str, str] = {}

    def resolve(rid: str, on_path: set[str]) -> str:
        if rid in out:
            return out[rid]
        if rid in on_path:
            raise InternalError(f"record links form a cycle through {rid}")
        parents = lefts.get(rid)
        if not parents:
            out[rid] = rid
            return rid
        on_path.add(rid)
        roots = {resolve(left, on_path) for left in sorted(parents)}
        on_path.discard(rid)
        out[rid] = next(iter(roots)) if len(roots) == 1 else rid
        return out[rid]

    for rid in sorted(ids, key=record_sort_key):
        resolve(rid, set())
    return out


@dataclass(frozen=True, slots=True)
class Subject:
    """One subject of a population: ``record`` carries its attributes (the entry itself, or the
    canonical record of a publication), ``members`` are its original entries."""

    record: BibRecord
    members: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Populations:
    pi: Mapping[str, str]
    entries: tuple[Subject, ...]
    publications: tuple[Subject, ...]
    #: Projected duplicate groups: (class value, sorted member entry ids).
    groups: tuple[tuple[str, tuple[str, ...]], ...]
    #: Entry id -> index into ``publications``.
    publication_of: Mapping[str, int]

    def subjects(self, population: Population) -> tuple[Subject, ...]:
        return self.entries if population is E else self.publications


def build_populations(result: AnalysisResult) -> Populations:
    """``E`` and ``U`` of section 2.1 (confirmed and probable groups collapsed)."""
    by_id = {r.record_id: r for r in result.records}
    pi = projection(result.records, result.record_links)
    entry_ids = [r.record_id for r in result.records if pi[r.record_id] == r.record_id]
    entry_set = set(entry_ids)
    entries = tuple(Subject(record=by_id[rid], members=(rid,)) for rid in entry_ids)

    groups: list[tuple[str, tuple[str, ...], str]] = []
    for g in result.duplicate_groups:  # sorted by group_id
        members = tuple(
            sorted({pi.get(m.record_id, m.record_id) for m in g.members} & entry_set, key=record_sort_key)
        )
        if len(members) < 2:
            continue
        canonical = pi.get(g.canonical_record_id, g.canonical_record_id)
        groups.append((g.cls.value, members, canonical if canonical in members else members[0]))

    # Union-find over the projected groups. They are disjoint by construction; overlapping
    # groups would be merged, keeping the canonical record of the first group by group_id.
    root: dict[str, str] = {rid: rid for rid in entry_ids}

    def find(x: str) -> str:
        while root[x] != x:
            root[x] = root[root[x]]
            x = root[x]
        return x

    canonical_of: dict[str, tuple[int, str]] = {}
    for index, (_, members, canonical) in enumerate(groups):
        tops = sorted({find(m) for m in members}, key=record_sort_key)
        keep = min([canonical_of.pop(t) for t in tops if t in canonical_of], default=(index, canonical))
        for t in tops[1:]:
            root[t] = tops[0]
        canonical_of[tops[0]] = keep
    clusters: dict[str, list[str]] = {}
    for rid in entry_ids:
        clusters.setdefault(find(rid), []).append(rid)
    pubs: list[Subject] = []
    for top, members_list in clusters.items():
        canonical = canonical_of[top][1] if top in canonical_of else members_list[0]
        pubs.append(Subject(record=by_id[canonical], members=tuple(members_list)))
    pubs.sort(key=lambda s: record_sort_key(s.record.record_id))
    publication_of = {m: i for i, s in enumerate(pubs) for m in s.members}
    return Populations(
        pi=pi,
        entries=entries,
        publications=tuple(pubs),
        groups=tuple((cls, members) for cls, members, _ in groups),
        publication_of=publication_of,
    )


# ============================================================================ citations (3.1)
def counting_source(citations: Iterable[CitationOccurrence]) -> CitationVia | None:
    """The first :data:`COUNTING_ORDER` class with at least one occurrence."""
    present = {c.via for c in citations}
    return next((via for via in COUNTING_ORDER if via in present), None)


def counted_occurrences(
    citations: Sequence[CitationOccurrence],
) -> tuple[CitationVia | None, tuple[CitationOccurrence, ...]]:
    """The counting source and its counted occurrences (``\\nocite`` excluded)."""
    source = counting_source(citations)
    if source is None:
        return None, ()
    counted = tuple(c for c in citations if c.via is source and (c.command or "").casefold() != "nocite")
    return source, counted


def citation_data_available(
    artifacts: Sequence[InputArtifact], citations: Sequence[CitationOccurrence]
) -> bool:
    """A manuscript, ``.aux`` or ``.bcf`` input is present (without artifact information: any
    citation occurrence)."""
    if not artifacts:
        return bool(citations)
    return any(
        a.role is InputRole.MANUSCRIPT or a.format in (InputFormat.AUX, InputFormat.BCF) for a in artifacts
    )


# ============================================================================ presence (2.5)
def presence(fv: FieldValue | None) -> Presence:
    """PRESENT / UNDETERMINED / ABSENT of one effective field value."""
    if fv is None:
        return "absent"
    if fv.uncertainty.confidence is Confidence.UNKNOWN or fv.value is None:
        return "undetermined"
    return "present" if fv.value.strip() else "absent"


def _view_confidence(record: BibRecord, view: str) -> Confidence | None:
    unc = record.view_uncertainty.get(view)
    return unc.confidence if unc is not None else None


def _type_undetermined(record: BibRecord) -> bool:
    return _view_confidence(record, "entry_type") is Confidence.UNKNOWN


def has_doi(fields: Mapping[str, FieldValue]) -> bool:
    """HAS_DOI (section 3.6): the ``doi`` field is PRESENT and normalizes to a valid DOI."""
    fv = fields.get("doi")
    if fv is None or presence(fv) != "present" or fv.value is None:
        return False
    return normalize_doi(
        fv.value, reasons=fv.uncertainty.reasons, alternatives=fv.uncertainty.alternatives
    ).valid


# ============================================================================ names (3.2, 3.3)
def fold(text: str) -> str:
    """NFKC, NFD without combining marks, casefold, letters and digits only. No
    transliteration: non-Latin scripts are kept."""
    nfkc = unicodedata.normalize("NFKC", text)
    stripped = "".join(ch for ch in unicodedata.normalize("NFD", nfkc) if unicodedata.category(ch) != "Mn")
    return "".join(ch for ch in stripped.casefold() if unicodedata.category(ch)[0] in "LN")


def family_key(person: Person) -> str:
    """``fold(literal)`` for literal names, else ``fold(von + family)``; empty for ``others``."""
    if person.is_others:
        return ""
    if person.literal is not None:
        return fold(person.literal)
    return fold(" ".join(p for p in (person.von, person.family) if p))


def initials(person: Person) -> str:
    """First folded character of each given-name token (split on whitespace, ``.`` and ``-``)."""
    if person.is_others or person.literal is not None or not person.given:
        return ""
    text = person.given
    for sep in _INITIAL_SEPARATORS:
        text = text.replace(sep, " ")
    out = []
    for token in text.split():
        folded = fold(token)
        if folded:
            out.append(folded[0])
    return "".join(out)


def author_bucket(person: Person) -> str | None:
    """``family_key/first initial`` (``doe/j``, ``doe/``), ``None`` for a name without a key."""
    key = family_key(person)
    return f"{key}/{initials(person)[:1]}" if key else None


def match_person(a: Person, m: Person) -> TriState:
    """Rules M1-M5 of section 3.3."""
    if a.orcid is not None and m.orcid is not None:
        return TriState.TRUE if a.orcid == m.orcid else TriState.FALSE
    if family_key(a) != family_key(m):
        return TriState.FALSE
    ia, im = initials(a), initials(m)
    if ia and im:
        short, long_ = sorted((ia, im), key=len)
        return TriState.TRUE if long_.startswith(short) else TriState.FALSE
    if not ia and not im:
        return TriState.TRUE
    return TriState.UNKNOWN


def _keyed(persons: Iterable[Person]) -> list[Person]:
    return [p for p in persons if not p.is_others and family_key(p)]


def self_citation(record: BibRecord, manuscript: Sequence[Person]) -> TriState:
    """``self(r)`` of section 3.3 against the keyed manuscript authors."""
    if record.authors:
        persons, view = record.authors, "authors"
    elif _view_confidence(record, "authors") is Confidence.UNKNOWN:
        return TriState.UNKNOWN  # the author list could not be parsed: do not fall back to editors
    else:
        persons, view = record.editors, "editors"
    conf = _view_confidence(record, view)
    keyed = _keyed(persons)
    if (conf is not None and _CONFIDENCE_RANK[conf] < _CONFIDENCE_RANK[Confidence.MEDIUM]) or not keyed:
        return TriState.UNKNOWN
    unknown = any(p.is_others for p in persons)
    for a in keyed:
        for m in manuscript:
            outcome = match_person(a, m)
            if outcome is TriState.TRUE:
                return TriState.TRUE
            if outcome is TriState.UNKNOWN:
                unknown = True
    return TriState.UNKNOWN if unknown else TriState.FALSE


# ============================================================================ venues (3.4)
def _fold_tokens(text: str) -> str:
    return venue_key(text, TitleSource.PLAIN)


def venue_bucket(text: str, index: VenueIndex | None) -> str:
    """The venue key: the folded value, replaced by the folded full title when it is a listed
    abbreviation (and not itself a listed full title). Several listing rows are resolved by the
    index order (the order of the vendored lists), so the result is deterministic."""
    key = _fold_tokens(text)
    if index is None or not key:
        return key
    rows = index.by_key.get(key, ())
    if not rows or any(_fold_tokens(index.rows[i].full) == key for i in rows):
        return key
    for i in rows:
        row = index.rows[i]
        if any(_fold_tokens(a) == key for a in row.abbreviations):
            return _fold_tokens(row.full)
    return key


# ============================================================================ the computation
@dataclass
class _Run:
    inp: StatsInput
    pops: Populations
    fields: dict[str, dict[str, FieldValue]]
    verification: dict[str, VerificationResult]
    citation_available: bool
    entry_counts: dict[str, int]
    publication_counts: dict[int, int]
    occurrence_count: int
    manuscript: tuple[Person, ...]
    style_evaluated: bool
    style_resolved: bool
    diagnostics: dict[bytes, Diagnostic] = field(default_factory=dict)

    def note(self, d: Diagnostic) -> None:
        self.diagnostics[d.stable_json()] = d

    def eff(self, record: BibRecord) -> dict[str, FieldValue]:
        return self.fields[record.record_id]


def _value(
    d: MetricDefinition,
    population: Population,
    stratum: str = "",
    *,
    numerator: int,
    denominator: int | None = None,
    unknown: int = 0,
    na: int = 0,
    breakdown: Mapping[str, int] | None = None,
) -> MetricValue:
    if d.kind == "count":
        value: str | None = str(numerator)
        denominator = None
    elif d.kind == "ratio":
        value = ratio_value(numerator, denominator or 0)
        denominator = denominator or 0
    else:
        value = None
    return MetricValue(
        key=d.key,
        version=d.version,
        kind=d.kind,
        population=population,
        stratum=stratum,
        numerator=numerator,
        denominator=denominator,
        value=value,
        excluded_unknown=unknown,
        not_applicable=na,
        breakdown=dict(sorted((breakdown or {}).items())),
    )


Outcome = Literal["na", "unknown"]


def _distribution(
    d: MetricDefinition,
    population: Population,
    subjects: Sequence[Subject],
    bucket: Callable[[Subject], str | Outcome],
) -> MetricValue:
    """A single-valued distribution: ``bucket`` returns the bucket, ``"na"`` or ``"unknown"``.
    Bucket strings never collide with the two markers because callers prefix or format them."""
    counts: Counter[str] = Counter()
    unknown = na = 0
    for s in subjects:
        b = bucket(s)
        if b == "na":
            na += 1
        elif b == "unknown":
            unknown += 1
        else:
            counts[b] += 1
    total = sum(counts.values())
    return _value(d, population, numerator=total, denominator=total, unknown=unknown, na=na, breakdown=counts)


def _ratio(
    d: MetricDefinition,
    population: Population,
    subjects: Sequence[Subject],
    classify: Callable[[Subject], TriState | Outcome],
) -> MetricValue:
    """A subject ratio: ``classify`` returns TRUE (in A and B), FALSE (in B), ``"unknown"``
    or ``"na"``."""
    a = b = unknown = na = 0
    for s in subjects:
        c = classify(s)
        if c == "na":
            na += 1
        elif c == "unknown":
            unknown += 1
        else:
            b += 1
            a += c is TriState.TRUE
    return _value(d, population, numerator=a, denominator=b, unknown=unknown, na=na)


# -- 5.1 - 5.5 -----------------------------------------------------------------------------------
def _bibliography_size(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    return [_value(d, p, numerator=len(run.pops.entries))]


def _unique_publications(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    if not run.inp.duplicates_run:
        run.note(diagnostic("stats.duplicates_not_run"))
    return [_value(d, p, numerator=len(run.pops.publications))]


def _duplicate_groups(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    by_class = Counter(cls for cls, _ in run.pops.groups)
    out = [_value(d, p, numerator=len(run.pops.groups))]
    out.extend(_value(d, p, cls, numerator=n) for cls, n in sorted(by_class.items()))
    return out


def _duplicate_rate(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    n_e = len(run.pops.entries)
    return [_value(d, p, numerator=n_e - len(run.pops.publications), denominator=n_e)]


def _endpoint_subject(run: _Run, endpoint: str, group_members: Mapping[str, tuple[str, ...]]) -> int | None:
    """The publication an endpoint (a record id or ``group:<id>``) projects to; ``None`` when it
    names nothing known or spans several publications."""
    pops = run.pops
    members = (
        group_members.get(endpoint[len("group:") :], ()) if endpoint.startswith("group:") else (endpoint,)
    )
    subjects = {pops.publication_of[pops.pi[m]] for m in members if m in pops.pi}
    return next(iter(subjects)) if len(subjects) == 1 else None


def _related_link_count(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    group_members = {
        g.group_id: tuple(m.record_id for m in g.members) for g in run.inp.result.duplicate_groups
    }
    by_kind: Counter[str] = Counter()
    kinds: set[str] = set()
    for link in run.inp.result.related_links:
        kinds.add(link.kind.value)
        a = _endpoint_subject(run, link.a, group_members)
        b = _endpoint_subject(run, link.b, group_members)
        if a is not None and b is not None and a != b:
            by_kind[link.kind.value] += 1
    out = [_value(d, p, numerator=sum(by_kind.values()))]
    out.extend(_value(d, p, kind, numerator=by_kind[kind]) for kind in sorted(kinds))
    return out


# -- 5.6 - 5.10 ----------------------------------------------------------------------------------
def _year_distribution(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    def bucket(s: Subject) -> str | Outcome:
        r = s.record
        if r.issued is None or _view_confidence(r, "issued") is Confidence.UNKNOWN:
            return "unknown"
        return f"{r.issued.year:04d}"

    return [_distribution(d, p, run.pops.subjects(p), bucket)]


def _type_distribution(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    def bucket(s: Subject) -> str | Outcome:
        return "unknown" if _type_undetermined(s.record) else f"type:{s.record.entry_type}"

    value = _distribution(d, p, run.pops.subjects(p), bucket)
    return [_strip_prefix(value, "type:")]


def _strip_prefix(value: MetricValue, prefix: str) -> MetricValue:
    """Remove the marker-avoiding prefix from breakdown keys."""
    if not value.breakdown:
        return value
    breakdown = {k[len(prefix) :]: v for k, v in value.breakdown.items()}
    return value.model_copy(update={"breakdown": dict(sorted(breakdown.items()))})


def _first_present(fields: Mapping[str, FieldValue], names: Sequence[str]) -> tuple[Presence, str | None]:
    """The first PRESENT value among ``names``; else undetermined if any is, else absent."""
    state: Presence = "absent"
    for name in names:
        fv = fields.get(name)
        pres = presence(fv)
        if pres == "present" and fv is not None and fv.value is not None:
            return "present", fv.value
        if pres == "undetermined":
            state = "undetermined"
    return state, None


def _venue_distribution(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    index = run.inp.venue_index

    def bucket(s: Subject) -> str | Outcome:
        r = s.record
        if _type_undetermined(r):
            return "unknown"
        fields = run.eff(r)
        container = _CONTAINER_FIELDS.get(r.entry_type)
        if container is not None:
            state, text = _first_present(fields, container)
            if state != "present" or text is None:
                return "unknown"
            key = venue_bucket(text, index)
            return f"venue:{key}" if key else "unknown"
        state, _ = _first_present(fields, _ANY_CONTAINER)
        if state == "present":
            return "na"  # another type with a container field: not a venue-bearing type
        state, server = _first_present(fields, _EPRINT_FIELDS)
        if state == "present" and server is not None:
            name = fold(server)
            return f"venue:eprint:{name}" if name else "na"
        if r.identifiers.arxiv is not None:
            return "venue:eprint:arxiv"
        return "na"

    value = _distribution(d, p, run.pops.subjects(p), bucket)
    return [_strip_prefix(value, "venue:")]


def _publisher_distribution(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    def bucket(s: Subject) -> str | Outcome:
        r = s.record
        fv = run.eff(r).get("publisher")
        pres = presence(fv)
        if pres == "present" and fv is not None and fv.value is not None:
            key = _fold_tokens(fv.value)
            return f"publisher:{key}" if key else "unknown"
        if _type_undetermined(r):
            return "unknown"
        if r.entry_type not in PUBLISHER_TYPES:
            return "na"
        return "unknown"

    value = _distribution(d, p, run.pops.subjects(p), bucket)
    return [_strip_prefix(value, "publisher:")]


def _author_distribution(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    counts: Counter[str] = Counter()
    contributing = unknown = 0
    for s in run.pops.subjects(p):
        r = s.record
        conf = _view_confidence(r, "authors")
        buckets = {b for b in (author_bucket(a) for a in r.authors) if b is not None}
        if (
            not r.authors
            or (conf is not None and _CONFIDENCE_RANK[conf] < _CONFIDENCE_RANK[Confidence.MEDIUM])
            or not buckets
        ):
            unknown += 1
            continue
        contributing += 1
        counts.update(buckets)
    return [
        _value(
            d, p, numerator=sum(counts.values()), denominator=contributing, unknown=unknown, breakdown=counts
        )
    ]


# -- 5.11 - 5.14 ---------------------------------------------------------------------------------
def _citation_occurrence_count(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    if not run.citation_available:
        run.note(diagnostic("stats.no_citation_data", {"metric": d.key}))
        return []
    return [_value(d, p, numerator=run.occurrence_count)]


def _count_of(run: _Run, p: Population, s: Subject) -> int:
    if p is E:
        return run.entry_counts.get(s.record.record_id, 0)
    return run.publication_counts.get(run.pops.publication_of[s.members[0]], 0)


def _citation_frequency(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    def bucket(s: Subject) -> str | Outcome:
        if not run.citation_available:
            return "na"
        return str(_count_of(run, p, s))

    return [_distribution(d, p, run.pops.subjects(p), bucket)]


def _cited_entry_ratio(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    def classify(s: Subject) -> TriState | Outcome:
        if not run.citation_available:
            return "na"
        return TriState.TRUE if _count_of(run, p, s) >= 1 else TriState.FALSE

    return [_ratio(d, p, run.pops.subjects(p), classify)]


def _self_citation_ratio(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    manuscript = run.manuscript
    if not manuscript:
        run.note(diagnostic("stats.manuscript_authors_unknown", {"metric": d.key}))

    def classify(s: Subject) -> TriState | Outcome:
        if not manuscript:
            return "na"
        outcome = self_citation(s.record, manuscript)
        return "unknown" if outcome is TriState.UNKNOWN else outcome

    return [_ratio(d, p, run.pops.subjects(p), classify)]


# -- 5.15 - 5.17 ---------------------------------------------------------------------------------
def _doi_coverage(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    def classify(s: Subject) -> TriState | Outcome:
        r = s.record
        if _type_undetermined(r):
            return "unknown"
        if r.entry_type not in DOI_TYPES:
            return "na"
        fields = run.eff(r)
        if presence(fields.get("doi")) == "undetermined":
            return "unknown"
        return TriState.TRUE if has_doi(fields) else TriState.FALSE

    return [_ratio(d, p, run.pops.subjects(p), classify)]


SlotState = Literal["satisfied", "unsatisfied", "undetermined"]


def _requirements(run: _Run, record: BibRecord) -> tuple[tuple[str, ...], ...] | None:
    model: Literal["bibtex", "biblatex"] = "biblatex" if run.inp.backend == "biber" else "bibtex"
    reqs = required_for(record.entry_type, model)
    return reqs or None


def _slot(fields: Mapping[str, FieldValue], requirement: Sequence[str]) -> SlotState:
    states = [presence(fields.get(name)) for name in requirement]
    if "present" in states:
        return "satisfied"
    return "undetermined" if "undetermined" in states else "unsatisfied"


def _field_completeness(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    strata: dict[str, list[int]] = {}  # stratum -> [satisfied, evaluated, undetermined]
    total_unknown = na = 0
    for s in run.pops.subjects(p):
        r = s.record
        if _type_undetermined(r):
            total_unknown += 1
            continue
        reqs = _requirements(run, r)
        if reqs is None:
            na += 1
            continue
        fields = run.eff(r)
        for req in reqs:
            cell = strata.setdefault(f"{r.entry_type}/{'|'.join(req)}", [0, 0, 0])
            state = _slot(fields, req)
            if state == "undetermined":
                cell[2] += 1
            else:
                cell[1] += 1
                cell[0] += state == "satisfied"
    a = sum(c[0] for c in strata.values())
    b = sum(c[1] for c in strata.values())
    slots_unknown = sum(c[2] for c in strata.values())
    out = [_value(d, p, numerator=a, denominator=b, unknown=slots_unknown + total_unknown, na=na)]
    out.extend(
        _value(d, p, stratum, numerator=c[0], denominator=c[1], unknown=c[2])
        for stratum, c in sorted(strata.items())
    )
    return out


def _entry_completeness(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    strata: dict[str, list[int]] = {}  # entry type -> [complete, evaluated, undetermined]
    total_unknown = na = 0
    for s in run.pops.subjects(p):
        r = s.record
        if _type_undetermined(r):
            total_unknown += 1
            continue
        reqs = _requirements(run, r)
        if reqs is None:
            na += 1
            continue
        fields = run.eff(r)
        states = {_slot(fields, req) for req in reqs}
        cell = strata.setdefault(r.entry_type, [0, 0, 0])
        if "unsatisfied" in states:
            cell[1] += 1
        elif "undetermined" in states:
            cell[2] += 1
        else:
            cell[0] += 1
            cell[1] += 1
    a = sum(c[0] for c in strata.values())
    b = sum(c[1] for c in strata.values())
    unknown = sum(c[2] for c in strata.values()) + total_unknown
    out = [_value(d, p, numerator=a, denominator=b, unknown=unknown, na=na)]
    out.extend(
        _value(d, p, stratum, numerator=c[0], denominator=c[1], unknown=c[2])
        for stratum, c in sorted(strata.items())
    )
    return out


# -- 5.18 - 5.21 ---------------------------------------------------------------------------------
def _verdict_distribution(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    def bucket(s: Subject) -> str | Outcome:
        v = run.verification.get(s.record.record_id)
        return "na" if v is None else v.verdict.value  # upper-case values never equal the markers

    return [_distribution(d, p, run.pops.subjects(p), bucket)]


def _verified_ratio(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    def classify(s: Subject) -> TriState | Outcome:
        v = run.verification.get(s.record.record_id)
        if v is None or v.verdict is Verdict.NOT_CHECKED:
            return "na"
        if v.verdict is Verdict.UNRESOLVED:
            return "unknown"
        return TriState.TRUE if v.verdict in _VERIFIED else TriState.FALSE

    return [_ratio(d, p, run.pops.subjects(p), classify)]


def _provider_outcome_distribution(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    subjects = run.pops.subjects(p)
    per_provider: dict[str, Counter[str]] = {}
    for s in subjects:
        v = run.verification.get(s.record.record_id)
        if v is None:
            continue
        for row in v.coverage:
            counts = per_provider.setdefault(row.provider, Counter())
            if row.unavailable_reason is UnavailableReason.DISABLED:
                continue
            counts[row.outcome.value] += 1
    out: list[MetricValue] = []
    for provider, counts in sorted(per_provider.items()):
        total = sum(counts.values())
        out.append(
            _value(
                d, p, provider, numerator=total, denominator=total, na=len(subjects) - total, breakdown=counts
            )
        )
    return out


def _retraction_status_distribution(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    def bucket(s: Subject) -> str | Outcome:
        v = run.verification.get(s.record.record_id)
        return "na" if v is None else f"status:{v.retraction.status.value}"

    return [_strip_prefix(_distribution(d, p, run.pops.subjects(p), bucket), "status:")]


# -- 5.22 - 5.23 ---------------------------------------------------------------------------------
def _style_rule_ids(run: _Run) -> set[str]:
    ids = {rid for rid in run.inp.style_rules if rid != _STYLE_ENGINE_UNAVAILABLE}
    ids.update(
        i.rule_id
        for i in run.inp.result.issues
        if i.category is RuleCategory.STYLE and i.rule_id != _STYLE_ENGINE_UNAVAILABLE
    )
    return ids


def _style_violation_count(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    if not run.style_evaluated:
        run.note(diagnostic("stats.style_not_evaluated", {"metric": d.key}))
        return []
    style_ids = _style_rule_ids(run)
    open_counts: Counter[str] = Counter(
        i.rule_id
        for i in run.inp.result.issues
        if i.category is RuleCategory.STYLE
        and i.rule_id != _STYLE_ENGINE_UNAVAILABLE
        and i.severity is not Severity.OFF
        and i.baseline_state is not BaselineState.ABSENT
    )
    evaluated = {a.rule_id for a in run.inp.result.rule_applicability if a.rule_id in style_ids}
    strata = sorted(evaluated | set(open_counts))
    out = [_value(d, p, numerator=sum(open_counts.values()))]
    out.extend(_value(d, p, rule_id, numerator=open_counts[rule_id]) for rule_id in strata)
    return out


def _style_violation_rate(run: _Run, d: MetricDefinition, p: Population) -> list[MetricValue]:
    n_e = len(run.pops.entries)
    if not run.style_evaluated:
        # No style resolved: not applicable. A style whose engine was unavailable: every
        # subject is not evaluable (unknown).
        if run.style_resolved:
            return [_value(d, p, numerator=0, denominator=0, unknown=n_e)]
        return [_value(d, p, numerator=0, denominator=0, na=n_e)]
    style_ids = _style_rule_ids(run)
    rows = [a for a in run.inp.result.rule_applicability if a.rule_id in style_ids]
    out: list[MetricValue] = []
    a = b = unknown = na = 0
    for row in rows:
        r_a, r_b = row.findings, row.passed + row.findings
        r_unknown = row.not_evaluable + row.unknown
        out.append(
            _value(
                d, p, row.rule_id, numerator=r_a, denominator=r_b, unknown=r_unknown, na=row.not_applicable
            )
        )
        if run.inp.style_rules.get(row.rule_id, "entry") == "entry":
            a, b, unknown, na = a + r_a, b + r_b, unknown + r_unknown, na + row.not_applicable
    out.append(_value(d, p, numerator=a, denominator=b, unknown=unknown, na=na))
    return out


_METRICS: Final[Mapping[str, Callable[[_Run, MetricDefinition, Population], list[MetricValue]]]] = {
    "bibliography_size": _bibliography_size,
    "unique_publications": _unique_publications,
    "duplicate_groups": _duplicate_groups,
    "duplicate_rate": _duplicate_rate,
    "related_link_count": _related_link_count,
    "year_distribution": _year_distribution,
    "type_distribution": _type_distribution,
    "venue_distribution": _venue_distribution,
    "publisher_distribution": _publisher_distribution,
    "author_distribution": _author_distribution,
    "citation_occurrence_count": _citation_occurrence_count,
    "citation_frequency": _citation_frequency,
    "cited_entry_ratio": _cited_entry_ratio,
    "self_citation_ratio": _self_citation_ratio,
    "doi_coverage": _doi_coverage,
    "field_completeness": _field_completeness,
    "entry_completeness": _entry_completeness,
    "verdict_distribution": _verdict_distribution,
    "verified_ratio": _verified_ratio,
    "provider_outcome_distribution": _provider_outcome_distribution,
    "retraction_status_distribution": _retraction_status_distribution,
    "style_violation_count": _style_violation_count,
    "style_violation_rate": _style_violation_rate,
}


def _prepare(inp: StatsInput) -> _Run:
    result = inp.result
    pops = build_populations(result)
    available = citation_data_available(inp.artifacts, result.citations)
    entry_counts: dict[str, int] = {}
    publication_counts: dict[int, int] = {}
    occurrences = 0
    diagnostics: dict[bytes, Diagnostic] = {}
    if available:
        source, counted = counted_occurrences(result.citations)
        occurrences = len(counted)
        if source is not None:
            d = diagnostic("stats.citation_source", {"via": source.value})
            diagnostics[d.stable_json()] = d
        entry_set = {s.record.record_id for s in pops.entries}
        for occ in counted:
            cited = {pops.pi.get(r, r) for r in occ.resolved_record_ids} & entry_set
            for rid in sorted(cited):
                entry_counts[rid] = entry_counts.get(rid, 0) + 1
            for pub in sorted({pops.publication_of[rid] for rid in cited}):
                publication_counts[pub] = publication_counts.get(pub, 0) + 1
    manuscript = tuple(_keyed(inp.manuscript_authors))
    renders = result.renders
    return _Run(
        inp=inp,
        pops=pops,
        fields={r.record_id: r.effective_fields() for r in result.records},
        verification={v.record_id: v for v in result.verifications},
        citation_available=available,
        entry_counts=entry_counts,
        publication_counts=publication_counts,
        occurrence_count=occurrences,
        manuscript=manuscript,
        style_evaluated=any(r.status in _EVALUATED_RENDERS for r in renders),
        style_resolved=bool(renders),
        diagnostics=diagnostics,
    )


def compute_metrics(definitions: Sequence[MetricDefinition], inp: StatsInput) -> StatsOutput:
    """Every metric of ``definitions`` for each of its populations, sorted by the result key.

    A definition whose key has no computation, or that lists a population the metric does not
    support, is an :class:`InternalError` (the packaged catalogue and this module disagree)."""
    run = _prepare(inp)
    values: list[MetricValue] = []
    for d in sorted(definitions, key=lambda x: x.key):
        fn = _METRICS.get(d.key)
        if fn is None:
            raise InternalError(f"metric {d.key!r} has no computation")
        unsupported = [p.value for p in d.populations if p not in SUPPORTED_POPULATIONS[d.key]]
        if unsupported:
            raise InternalError(f"metric {d.key!r} does not support population(s) {unsupported}")
        for population in d.populations:
            computed = fn(run, d, population)
            if not d.emits_total:
                computed = [v for v in computed if v.stratum]
            values.extend(computed)
    values.sort(key=RESULT_SORT_KEYS["metrics"])
    keys = [RESULT_SORT_KEYS["metrics"](v) for v in values]
    if len(set(keys)) != len(keys):
        raise InternalError("metric values are not unique by (key, population, stratum)")
    return StatsOutput(
        metrics=tuple(values),
        diagnostics=tuple(run.diagnostics[k] for k in sorted(run.diagnostics)),
    )
