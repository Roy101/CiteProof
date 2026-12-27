"""Plan provider requests for an entry (VERIFICATION_PROTOCOL.md section 9). The privacy boundary
for outbound data lives here.

Every planned request is a :class:`PlannedRequest` carrying the exact
:class:`~citeproof.model.provider.OutboundQuery` that may leave the machine: one identifier, or a
title plus up to :data:`SEARCH_MAX_SURNAMES` surnames and a year. There is no way to express a
venue, an abstract or a raw reference string. Every query is checked with
``PrivacyPolicy.violations``; a refused query becomes ``UNAVAILABLE(privacy_blocked)`` and is
never sent. A disabled provider gives ``UNAVAILABLE(disabled)``.

Plan order (section 9):

1. **doi.org/ra** for every DOI reading of the run: de-duplicated, sorted, chunked into
   ``max_batch`` slices (:func:`plan_ra_batches`).
2. **Routing** of each registered reading to its agency's registry, then an OpenAlex singleton
   (:func:`plan_doi_routes`): Crossref -> ``crossref`` then ``openalex``; DataCite ->
   ``datacite`` then ``openalex``; any other agency -> ``openalex`` only. A reading that does not
   exist, or whose agency is unknown, is not routed.
3. **arXiv ids** (when ``arxiv`` is an allowed identifier type, ADR-019): ``datacite``
   ``10.48550/arxiv.<id>`` first, then ``arxiv`` only after DataCite answered NOT_FOUND
   (:func:`plan_arxiv_followup`). An arXiv id the entry also carries as a ``10.48550`` DOI is
   covered by the DOI route.
4. **Other persistent identifiers**, each routed to the registry that owns or indexes it
   (:data:`IDENTIFIER_ROUTES`): DBLP key -> ``dblp``; PMID -> ``pubmed``; PMCID -> ``europepmc``;
   OpenAlex work id -> ``openalex``; Semantic Scholar paper id and CorpusId ->
   ``semanticscholar``. A route whose provider is disabled is ``UNAVAILABLE(disabled)``; a type
   the privacy policy does not allow is ``UNAVAILABLE(privacy_blocked)``. ISBN and ISSN have
   no lookup (comparison fields only).
5. **Europe PMC for biomedical works** (:func:`biomedical`): an entry that carries a PMID or a
   PMCID is a biomedical work, and Europe PMC is consulted once for it: by the PMCID route
   above, or, for an entry with a PMID only, by its PMID (step ``identifier.pmid.europepmc``,
   after the PubMed lookup). Europe PMC owns neither identifier: its answers add a candidate
   (a second NLM source with the PMCID, the DOI and the publication-type and
   comment/correction status), never an absence fact.
6. **Search** (:func:`plan_search`), only when no identifier produced a validated identifier
   match, in the per-work-kind provider order of section 9.2, with the fields each provider
   receives.

A reference of a plain-text list that was not read reliably is not looked up the same way
(VERIFICATION_PROTOCOL.md section 7.3): read tier ``unreadable`` -> nothing at all (no
doi.org/ra reading, no identifier route, no search); ``identifier_only`` -> its identifiers
only, never a search.
7. At most one **relation lookup** per entry (:func:`plan_relation_lookup`, section 9.3), in
   ``RetrievalMode.RELATION``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from citeproof.config.models import CiteProofConfig
from citeproof.core.matching.comparators import WorkView, identifier_key
from citeproof.core.normalize.identifiers import arxiv_doi
from citeproof.core.normalize.names import family_key
from citeproof.core.normalize.titles import SEARCH_MAX_LENGTH
from citeproof.model.enums import (
    IdentifierType,
    Outcome,
    ReadTier,
    RetrievalMode,
    UnavailableReason,
    WorkKind,
)
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import OutboundQuery, PrivacyPolicy

__all__ = [
    "AGENCY_REGISTRY",
    "AGGREGATOR_PROVIDERS",
    "DOI_RA",
    "IDENTIFIER_ROUTES",
    "OPENALEX",
    "RECORD_REGISTRIES",
    "SEARCH_FIELDS",
    "SEARCH_MAX_SURNAMES",
    "SEARCH_ORDER",
    "IdentifierPlan",
    "Phase",
    "PlanSettings",
    "PlannedRequest",
    "RaAnswer",
    "biomedical",
    "chunk_identifiers",
    "plan_arxiv_followup",
    "plan_doi_routes",
    "plan_identifier_phase",
    "plan_ra_batches",
    "plan_relation_lookup",
    "plan_search",
    "run_doi_readings",
    "search_order",
    "search_surnames",
    "search_title_usable",
]

#: Fixed policy constant (section 17.2): surnames sent in a search.
SEARCH_MAX_SURNAMES: Final = 3

DOI_RA: Final = "doi_ra"
CROSSREF: Final = "crossref"
DATACITE: Final = "datacite"
OPENALEX: Final = "openalex"
DBLP: Final = "dblp"
ARXIV: Final = "arxiv"
PUBMED: Final = "pubmed"
EUROPEPMC: Final = "europepmc"
SEMANTICSCHOLAR: Final = "semanticscholar"

#: Providers that aggregate other sources' records: a record may merge several versions of a
#: work, its identifiers may join versions, and its values are not a registry's own.
AGGREGATOR_PROVIDERS: Final = frozenset({OPENALEX, SEMANTICSCHOLAR})
#: Registries of record: a record is the registry's own record of one version of a work, so it
#: can say which version an aggregator's merged work is (``resolve.merged_work_version@1``,
#: ``verdict.merged_versions@1``). Any other provider, a plugin's included, never can.
RECORD_REGISTRIES: Final = frozenset({CROSSREF, DATACITE, DBLP, ARXIV, PUBMED})

#: Registration agency (doi.org/ra ``RA`` value, casefolded) -> its 1.0 registry.
AGENCY_REGISTRY: Final[Mapping[str, str]] = {"crossref": CROSSREF, "datacite": DATACITE}

#: Phase I routes of the identifiers other than DOI and arXiv (section 9.1 step 4): identifier
#: type -> (provider, plan step), in plan order. Every type is sent only when
#: ``privacy.allowed_identifier_types`` lists it (ADR-019: all of them by default).
IDENTIFIER_ROUTES: Final[tuple[tuple[IdentifierType, str, str], ...]] = (
    (IdentifierType.DBLP, DBLP, "identifier.dblp"),
    (IdentifierType.PMID, PUBMED, "identifier.pmid"),
    (IdentifierType.PMCID, EUROPEPMC, "identifier.pmcid"),
    (IdentifierType.OPENALEX, OPENALEX, "identifier.openalex"),
    (IdentifierType.S2, SEMANTICSCHOLAR, "identifier.s2"),
    (IdentifierType.S2_CORPUS, SEMANTICSCHOLAR, "identifier.s2_corpus"),
)

_TEXT_ORDER: Final = (CROSSREF, OPENALEX, DBLP)
#: Search order per work kind (section 9.2).
SEARCH_ORDER: Final[Mapping[WorkKind, tuple[str, ...]]] = {
    WorkKind.JOURNAL_ARTICLE: _TEXT_ORDER,
    WorkKind.PROCEEDINGS_ARTICLE: _TEXT_ORDER,
    WorkKind.BOOK_CHAPTER: _TEXT_ORDER,
    WorkKind.EDITED_BOOK: _TEXT_ORDER,
    WorkKind.BOOK: _TEXT_ORDER,
    WorkKind.NOTICE: _TEXT_ORDER,
    WorkKind.PREPRINT: (DATACITE, OPENALEX, CROSSREF, DBLP),
    WorkKind.DATASET: (DATACITE, OPENALEX),
    WorkKind.SOFTWARE: (DATACITE, OPENALEX),
    WorkKind.THESIS: (OPENALEX, CROSSREF, DATACITE),
    WorkKind.REPORT: (OPENALEX, CROSSREF, DATACITE),
    WorkKind.STANDARD: (OPENALEX, CROSSREF, DATACITE),
    WorkKind.WEBPAGE: (OPENALEX, CROSSREF, DATACITE),
    WorkKind.OTHER: (CROSSREF, OPENALEX, DATACITE, DBLP),
    WorkKind.UNKNOWN: (CROSSREF, OPENALEX, DATACITE, DBLP),
}

#: What each search provider receives (section 9.2): (surnames sent, year sent). Every search
#: sends the title. ``dblp`` gets the first surname only. Providers not listed get the title.
SEARCH_FIELDS: Final[Mapping[str, tuple[int, bool]]] = {
    CROSSREF: (SEARCH_MAX_SURNAMES, True),
    OPENALEX: (0, False),
    DATACITE: (0, False),
    DBLP: (1, False),
}


class Phase(StrEnum):
    RA = "ra"
    IDENTIFIER = "identifier"
    SEARCH = "search"
    RELATION = "relation"


@dataclass(frozen=True, slots=True)
class PlanSettings:
    """What the planner needs from the configuration: the privacy policy and the enabled
    providers (sorted). ``extra_search_providers`` (plugins or 1.0 additions such as
    ``semanticscholar``) are appended to every search order, after the registries of
    section 9.2, when enabled."""

    privacy: PrivacyPolicy = field(default_factory=PrivacyPolicy)
    enabled: tuple[str, ...] = (
        ARXIV,
        CROSSREF,
        DATACITE,
        DBLP,
        DOI_RA,
        EUROPEPMC,
        OPENALEX,
        PUBMED,
        SEMANTICSCHOLAR,
    )
    extra_search_providers: tuple[str, ...] = ()

    @classmethod
    def from_config(
        cls, config: CiteProofConfig, *, extra_search_providers: Sequence[str] = ()
    ) -> PlanSettings:
        enabled = tuple(sorted(name for name, pc in config.providers.items() if pc.enabled))
        return cls(
            privacy=config.privacy,
            enabled=enabled,
            extra_search_providers=tuple(extra_search_providers),
        )

    def is_enabled(self, provider: str) -> bool:
        return provider in self.enabled


@dataclass(frozen=True, slots=True)
class PlannedRequest:
    """One planned provider call.

    ``query`` is what would be sent (``None`` only when no query can be formed, e.g. a search
    for an entry without a title). ``blocked`` is the ``UnavailableReason`` decided before
    sending (``privacy_blocked``, ``disabled``); ``violations`` lists the privacy reasons.
    ``step`` names the plan step (``identifier.doi.ra``, ``identifier.doi.registry``,
    ``identifier.doi.openalex``, ``identifier.arxiv.datacite``, ``identifier.arxiv.arxiv``,
    ``identifier.dblp``, ``identifier.pmid``, ``identifier.pmid.europepmc``,
    ``identifier.pmcid``, ``identifier.openalex``, ``identifier.s2``,
    ``identifier.s2_corpus``, ``search``, ``relation.doi.ra``, ``relation.doi.registry``,
    ``relation.doi.openalex``)."""

    provider: str
    phase: Phase
    step: str
    query: OutboundQuery | None
    blocked: UnavailableReason | None = None
    violations: tuple[str, ...] = ()

    @property
    def sendable(self) -> bool:
        return self.blocked is None and self.query is not None


@dataclass(frozen=True, slots=True)
class RaAnswer:
    """doi.org/ra's answer for one DOI reading: ``found`` with an agency, ``not_found`` ("DOI
    does not exist"), or ``unavailable``."""

    doi: str
    outcome: Outcome
    agency: str | None = None


@dataclass(frozen=True, slots=True)
class IdentifierPlan:
    """Phase I for one entry after doi.org/ra answered: the routed requests in plan order, the
    identifiers with no lookup route (``unsupported``; every identifier the work view carries
    has a route, so this stays empty unless a route is removed) and the DOI readings that
    cannot be routed (doi.org/ra unavailable or no answer, ``unrouted``)."""

    requests: tuple[PlannedRequest, ...] = ()
    unsupported: tuple[Identifier, ...] = ()
    unrouted: tuple[str, ...] = ()
    not_registered: tuple[str, ...] = ()
    registered_without_registry: tuple[str, ...] = field(default=())


# -- helpers ---------------------------------------------------------------------------------


def _lookup(
    provider: str,
    identifier: Identifier,
    settings: PlanSettings,
    *,
    phase: Phase,
    step: str,
    mode: RetrievalMode = RetrievalMode.IDENTIFIER_LOOKUP,
    source_type: IdentifierType | None = None,
) -> PlannedRequest:
    query = OutboundQuery(provider=provider, mode=mode, identifier=identifier)
    violations = list(settings.privacy.violations(query))
    if source_type is not None and source_type not in settings.privacy.allowed_identifier_types:
        violations.append(
            f"identifier derived from type {source_type.value!r}, not in privacy.allowed_identifier_types"
        )
    if violations:
        return PlannedRequest(
            provider, phase, step, query, UnavailableReason.PRIVACY_BLOCKED, tuple(violations)
        )
    if not settings.is_enabled(provider):
        return PlannedRequest(provider, phase, step, query, UnavailableReason.DISABLED)
    return PlannedRequest(provider, phase, step, query)


def chunk_identifiers(
    identifiers: Iterable[Identifier], max_batch: int
) -> tuple[tuple[Identifier, ...], ...]:
    """Sort (by type, value), de-duplicate and chunk into ``max_batch`` slices."""
    if max_batch < 1:
        raise ValueError("max_batch must be >= 1")
    unique = sorted({(i.type.value, i.value): i for i in identifiers}.items())
    items = [i for _, i in unique]
    return tuple(tuple(items[k : k + max_batch]) for k in range(0, len(items), max_batch))


def run_doi_readings(entries: Iterable[WorkView]) -> tuple[str, ...]:
    """Every DOI reading of the run, de-duplicated and sorted (section 9.1 step 1); unreadable
    references are left out."""
    return tuple(sorted({d for e in entries if e.read_tier is not ReadTier.UNREADABLE for d in e.dois}))


def plan_ra_batches(
    readings: Iterable[str], settings: PlanSettings, max_batch: int
) -> tuple[tuple[PlannedRequest, ...], ...]:
    """doi.org/ra batches: one :class:`PlannedRequest` per reading (the batch request's
    ``queries``), sorted and chunked into ``max_batch`` slices. A reading the privacy policy
    refuses (DOIs not allowed) is blocked."""
    ids = [Identifier(type=IdentifierType.DOI, value=r) for r in readings]
    return tuple(
        tuple(_lookup(DOI_RA, i, settings, phase=Phase.RA, step="identifier.doi.ra") for i in chunk)
        for chunk in chunk_identifiers(ids, max_batch)
    )


def plan_doi_routes(
    answer: RaAnswer, settings: PlanSettings, *, mode: RetrievalMode = RetrievalMode.IDENTIFIER_LOOKUP
) -> tuple[PlannedRequest, ...]:
    """Section 9.1 step 2: route one registered DOI reading. ``mode`` is ``relation`` for the
    relation lookup of section 9.3."""
    if answer.outcome is not Outcome.FOUND or not answer.agency:
        return ()
    doi = Identifier(type=IdentifierType.DOI, value=answer.doi)
    phase = Phase.RELATION if mode is RetrievalMode.RELATION else Phase.IDENTIFIER
    prefix = "relation" if mode is RetrievalMode.RELATION else "identifier"
    out: list[PlannedRequest] = []
    registry = AGENCY_REGISTRY.get(answer.agency.strip().casefold())
    if registry is not None:
        out.append(_lookup(registry, doi, settings, phase=phase, step=f"{prefix}.doi.registry", mode=mode))
    out.append(_lookup(OPENALEX, doi, settings, phase=phase, step=f"{prefix}.doi.openalex", mode=mode))
    return tuple(out)


def _arxiv_covered_by_doi(entry: WorkView) -> bool:
    """The entry carries its arXiv id also as a ``10.48550/arxiv.<id>`` DOI (section 18.2)."""
    if entry.arxiv is None:
        return False
    key = f"arxiv:{entry.arxiv}"
    return any(identifier_key(IdentifierType.DOI, d) == key for d in entry.dois)


def plan_identifier_phase(
    entry: WorkView, ra_answers: Mapping[str, RaAnswer], settings: PlanSettings
) -> IdentifierPlan:
    """Phase I for one entry (section 9.1), given doi.org/ra's answers by reading. Empty for an
    unreadable reference."""
    if entry.read_tier is ReadTier.UNREADABLE:
        return IdentifierPlan()
    requests: list[PlannedRequest] = []
    unrouted: list[str] = []
    not_registered: list[str] = []
    no_registry: list[str] = []
    for reading in entry.dois:
        answer = ra_answers.get(reading)
        if answer is None or answer.outcome is Outcome.UNAVAILABLE:
            unrouted.append(reading)
            continue
        if answer.outcome is Outcome.NOT_FOUND:
            not_registered.append(reading)
            continue
        if answer.agency is None or answer.agency.strip().casefold() not in AGENCY_REGISTRY:
            no_registry.append(reading)
        requests.extend(plan_doi_routes(answer, settings))

    if entry.arxiv is not None and not _arxiv_covered_by_doi(entry):
        derived = arxiv_doi(entry.arxiv)
        if derived is not None:
            requests.append(
                _lookup(
                    DATACITE,
                    Identifier(type=IdentifierType.DOI, value=derived),
                    settings,
                    phase=Phase.IDENTIFIER,
                    step="identifier.arxiv.datacite",
                    source_type=IdentifierType.ARXIV,
                )
            )
    unsupported: list[Identifier] = []
    for id_type, provider, step in IDENTIFIER_ROUTES:
        value = entry.identifier(id_type)
        if value is None:
            continue
        ident = Identifier(type=id_type, value=value)
        requests.append(_lookup(provider, ident, settings, phase=Phase.IDENTIFIER, step=step))
        if id_type is IdentifierType.PMID and entry.pmcid is None:
            # a biomedical work without a PMCID: Europe PMC by PMID (step 5)
            requests.append(
                _lookup(EUROPEPMC, ident, settings, phase=Phase.IDENTIFIER, step="identifier.pmid.europepmc")
            )
    return IdentifierPlan(
        requests=tuple(requests),
        unsupported=tuple(unsupported),
        unrouted=tuple(unrouted),
        not_registered=tuple(not_registered),
        registered_without_registry=tuple(no_registry),
    )


def biomedical(entry: WorkView) -> bool:
    """Section 9.1 step 5: the entry is a biomedical work (it carries a PMID or a PMCID), so
    Europe PMC is consulted for it."""
    return entry.pmid is not None or entry.pmcid is not None


def plan_arxiv_followup(
    entry: WorkView, datacite_outcome: Outcome, settings: PlanSettings
) -> PlannedRequest | None:
    """Section 9.1 step 3: the ``arxiv`` ``id_list`` lookup, planned only after DataCite answered
    NOT_FOUND for ``10.48550/arxiv.<id>``. One id per request, without version."""
    if entry.arxiv is None or datacite_outcome is not Outcome.NOT_FOUND:
        return None
    return _lookup(
        ARXIV,
        Identifier(type=IdentifierType.ARXIV, value=entry.arxiv),
        settings,
        phase=Phase.IDENTIFIER,
        step="identifier.arxiv.arxiv",
    )


# -- search ----------------------------------------------------------------------------------


def search_surnames(entry: WorkView, limit: int = SEARCH_MAX_SURNAMES) -> tuple[str, ...]:
    """The family names of the first ``limit`` authors as single tokens: their folded family
    key (``anyascii``, casefolded, non-word characters removed; CJK kept), at most 64 characters.
    Corporate (literal) names are not surnames and are skipped."""
    out: list[str] = []
    for person in entry.authors:
        if len(out) >= limit:
            break
        if person.literal is not None or person.is_others:
            continue
        key = "".join(family_key(person).split())[:64]
        if key:
            out.append(key)
    return tuple(out)


_NO_SEARCH_TIERS: Final = frozenset({ReadTier.UNREADABLE, ReadTier.IDENTIFIER_ONLY})
_BOOLEAN_OPS_RE: Final = re.compile(r"\b(AND|OR|NOT)\b")


def _openalex_title(title: str) -> str:
    """OpenAlex reads the literal upper-case words AND, OR and NOT as operators (section 8.1)."""
    return _BOOLEAN_OPS_RE.sub(lambda m: m.group(1).lower(), title)


def _search_query(provider: str, entry: WorkView) -> OutboundQuery | None:
    if not entry.title_search:
        return None
    title = " ".join(entry.title_search.split())[:SEARCH_MAX_LENGTH].strip()
    if not title:
        return None
    if provider == OPENALEX:
        title = _openalex_title(title)
    n_surnames, send_year = SEARCH_FIELDS.get(provider, (0, False))
    year = entry.years[0] if send_year and len(entry.years) == 1 else None
    return OutboundQuery(
        provider=provider,
        mode=RetrievalMode.SEARCH,
        title=title,
        title_confidence=entry.title_confidence,
        title_reasons=tuple(sorted(set(entry.title_reasons))),
        author_surnames=search_surnames(entry, n_surnames) if n_surnames else (),
        year=year,
    )


def search_order(work_kind: WorkKind, settings: PlanSettings) -> tuple[str, ...]:
    base = SEARCH_ORDER[work_kind]
    extras = tuple(p for p in settings.extra_search_providers if p not in base)
    return (*base, *extras)


def plan_search(entry: WorkView, settings: PlanSettings) -> tuple[PlannedRequest, ...]:
    """Section 9.2: one search per provider in the work kind's order. Without a title at
    ``privacy.min_title_confidence`` and without blocking reasons, every search is
    ``UNAVAILABLE(privacy_blocked)`` and nothing is sent (rule A1). Nothing is planned for a
    plain-text reference that was not read reliably (tier ``unreadable`` or ``identifier_only``)."""
    if entry.read_tier in _NO_SEARCH_TIERS:
        return ()
    out: list[PlannedRequest] = []
    for provider in search_order(entry.work_kind, settings):
        query = _search_query(provider, entry)
        if query is None:
            out.append(
                PlannedRequest(
                    provider,
                    Phase.SEARCH,
                    "search",
                    None,
                    UnavailableReason.PRIVACY_BLOCKED,
                    ("no title to search with",),
                )
            )
            continue
        violations = settings.privacy.violations(query)
        if violations:
            out.append(
                PlannedRequest(
                    provider, Phase.SEARCH, "search", query, UnavailableReason.PRIVACY_BLOCKED, violations
                )
            )
        elif not settings.is_enabled(provider):
            out.append(PlannedRequest(provider, Phase.SEARCH, "search", query, UnavailableReason.DISABLED))
        else:
            out.append(PlannedRequest(provider, Phase.SEARCH, "search", query))
    return tuple(out)


def search_title_usable(entry: WorkView, policy: PrivacyPolicy) -> bool:
    """True when the entry's title may be sent at all (confidence and reasons, section 9.2)."""
    if not entry.title_search or not policy.allow_search:
        return False
    if entry.title_confidence.rank < policy.min_title_confidence.rank:
        return False
    return not (set(entry.title_reasons) & set(policy.blocked_title_reasons))


# -- relation lookup -------------------------------------------------------------------------

#: Providers whose DOIs may belong to another version of the work (section 12.2, 14.3): a DOI
#: seen only there is looked up at its own registry before it can be proposed.
_SECONDARY_DOI_PROVIDERS: Final = frozenset({OPENALEX, DBLP})


def plan_relation_lookup(
    entry: WorkView,
    adopted_doi: str | None,
    seen_by: Iterable[str],
    settings: PlanSettings,
) -> PlannedRequest | None:
    """Section 9.3: at most one relation lookup per entry. Planned only when the entry has no
    DOI, the adopted record carries ``adopted_doi`` and every provider that reported that DOI
    (``seen_by``) is OpenAlex or DBLP. The request is a doi.org/ra lookup in ``relation``
    mode; its answer is routed with :func:`plan_doi_routes` (``mode=RELATION``), whose requests
    the providers answer with ``lookup_related`` (the candidates carry ``retrieval =
    relation``, so they are never treated as the entry's own identifier)."""
    if entry.dois or adopted_doi is None:
        return None
    providers = set(seen_by)
    if not providers or not providers <= _SECONDARY_DOI_PROVIDERS:
        return None
    return _lookup(
        DOI_RA,
        Identifier(type=IdentifierType.DOI, value=adopted_doi),
        settings,
        phase=Phase.RELATION,
        step="relation.doi.ra",
        mode=RetrievalMode.RELATION,
    )
