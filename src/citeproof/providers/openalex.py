"""OpenAlex provider: singleton ``/works/doi:``, batched ``filter=doi:``, ``title.search``.

Requests (docs/research/03, VERIFICATION_PROTOCOL.md sections 6, 9 and 15):

* **Singleton** ``GET /works/doi:{doi}`` (or ``/works/W…`` for an OpenAlex id). Free of
  charge. HTTP 404 with the JSON body ``{"error": "Not Found", ...}`` is the documented
  not-found answer (``openalex.404_singleton@1``).
* **Batch** ``GET /works?filter=doi:a|b|…`` for up to 100 DOIs. A DOI absent from the answer
  is never NOT_FOUND: it is re-tried singly (singletons are free), so only a singleton 404
  can say "no such work".
* **Search** ``GET /works?filter=title.search:<title>``. Only the title is sent. The upper-case
  boolean operators ``AND``/``OR``/``NOT`` are lower-cased and the filter-syntax characters
  ``,`` ``|`` ``:`` are replaced by spaces (the search ignores punctuation). A ``count: 0``
  answer is ``NOT_FOUND`` under ``openalex.search_no_results@1``: that only says "this
  search found nothing"; the verdict policy decides what it means.

Every list request carries ``include_pulled=true``: pulled (retracted, withdrawn, removed)
works are hidden from searches and lists otherwise, which would make a retracted reference
look fabricated (docs/research/03 section 1.5). All requests use one fixed ``select`` list.

Budget: keyless use shares a small daily budget per IP (0.1 USD per UTC day in the recorded
headers). Singletons cost nothing; list requests (title searches and ``filter=doi:`` batches)
cost 0.001 USD each, so about 100 per day. The rate-limit policy therefore has
``budget_scope="list"``: the rate-limit layer reads ``x-ratelimit-remaining-usd`` and the
price of list requests (``x-ratelimit-cost-usd`` on an answer, ``x-ratelimit-cost-required-usd``
on a refusal) and stops sending list requests once the remaining budget is below that price;
free singletons keep flowing. A 429 whose body names ``daily_budget``, or whose headers show a
remaining budget at zero or below the request's price, is ``UNAVAILABLE(budget_exhausted)``
(``openalex.budget_answer@1``), any other 429 ``UNAVAILABLE(rate_limited)``.

An optional user API key is sent by the network transport as ``Authorization: Bearer``
(a :class:`Credential` slot, declared only when ``ProviderContext.has_api_key``); the
provider never sees it. No ``mailto`` is sent (OpenAlex ignores it since February 2026).

Mapping: ``is_retracted``/``is_pulled`` become record ``flags``, ``pull_notice_works[]``
become :class:`UpdateNotice` objects (source ``openalex``), and DOIs/arXiv ids of other
locations (with a known source; locations without a source are low-trust, docs/research/03 section
1.2) become ``location`` relations, so the matcher can see that one OpenAlex work merges a
preprint and its published version (VERIFICATION_PROTOCOL.md section 1.3). A work whose own DOI
is the arXiv DOI while its primary location is a published venue (:func:`mixed_versions`) keeps
the arXiv DOI and id as ``location`` relations instead of its own identifiers, flagged
``openalex.preprint_doi_moved``. A primary location in a repository that is not a preprint server
gives way to the first location in a journal, conference or book source, or to no venue
(``openalex.repository_location@1``); an e-book platform's name is flagged
``openalex.platform_venue`` and never taken for a venue.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final
from urllib.parse import quote

from citeproof.core.normalize.identifiers import (
    ARXIV_DOI_PREFIX,
    arxiv_from_doi,
    clean_doi,
    normalize_arxiv,
    normalize_issn,
    normalize_openalex,
    normalize_pmcid,
    normalize_pmid,
)
from citeproof.core.normalize.names import person_from_display
from citeproof.core.normalize.titles import TitleSource
from citeproof.core.normalize.venues import is_preprint_venue
from citeproof.model.enums import (
    EvidenceKind,
    IdentifierType,
    Outcome,
    ProviderRole,
    QueryField,
    RetrievalMode,
    UnavailableReason,
    UpdateType,
    WorkKind,
)
from citeproof.model.evidence import Evidence, EvidenceRef
from citeproof.model.identifiers import Identifier, IdentifierSet
from citeproof.model.person import Person
from citeproof.model.provider import (
    LookupResult,
    OutboundQuery,
    ProviderRecord,
    Relation,
    UpdateNotice,
    relation_sort_key,
    update_sort_key,
)
from citeproof.model.record import DateParts
from citeproof.providers.base import (
    Provider,
    ProviderCall,
    ProviderCapabilities,
    RateHeaderRule,
    RateLimitPolicy,
    default_http_outcome,
)
from citeproof.providers.transport import Credential, HttpRequest, HttpResponse, exchange_for_response

__all__ = [
    "API_BASE",
    "BUDGET_HEADER",
    "COST_HEADER",
    "COST_REQUIRED_HEADER",
    "MAX_BATCH",
    "NOT_FOUND_SINGLETON",
    "PLATFORM_VENUE_FLAG",
    "SEARCH_NO_RESULTS",
    "SELECT_FIELDS",
    "OpenAlexProvider",
    "mixed_versions",
    "openalex_title_filter",
    "openalex_work_kind",
]

API_BASE: Final = "https://api.openalex.org"
#: Documented not-found rule of a singleton lookup (VERIFICATION_PROTOCOL.md section 6).
NOT_FOUND_SINGLETON: Final = "openalex.404_singleton@1"
#: A title search that matched nothing (``meta.count == 0``, empty ``results``).
SEARCH_NO_RESULTS: Final = "openalex.search_no_results@1"
#: Response header holding the remaining daily budget in US dollars.
BUDGET_HEADER: Final = "x-ratelimit-remaining-usd"
#: Price of the request just answered (0 for a free singleton), in US dollars.
COST_HEADER: Final = "x-ratelimit-cost-usd"
#: Price of the request just refused for lack of budget, in US dollars.
COST_REQUIRED_HEADER: Final = "x-ratelimit-cost-required-usd"
#: Maximum OR-values per filter (docs/research/03 section 1.1).
MAX_BATCH: Final = 100
#: Root-level fields requested from every endpoint (``select`` accepts root fields only).
SELECT_FIELDS: Final[tuple[str, ...]] = (
    "id",
    "doi",
    "title",
    "display_name",
    "alternate_titles",
    "publication_year",
    "publication_date",
    "type",
    "authorships",
    "primary_location",
    "locations",
    "biblio",
    "ids",
    "is_retracted",
    "is_pulled",
    "pull_notice_works",
)
_SELECT: Final = ",".join(SELECT_FIELDS)
_WORK_URL_PREFIX: Final = "https://openalex.org/"
_ORCID_RE: Final = re.compile(r"([0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X])$")
_DATE_RE: Final = re.compile(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$")
_OPERATOR_RE: Final = re.compile(r"\b(AND|OR|NOT)\b")
_FILTER_SYNTAX_RE: Final = re.compile(r"[,|:]")
#: Characters kept literally in a DOI path segment (RFC 3986 pchar without '%').
_PATH_SAFE: Final = "/:@!$&'()*+,;=-._~"
#: DOIs that cannot be written as one OR-value of a ``doi:`` filter are looked up singly.
_UNBATCHABLE_RE: Final = re.compile(r'[,|"]')
_ARXIV_LOCATION_RE: Final = re.compile(r"^pmh:oai:arxiv\.org:(.+)$", re.IGNORECASE)

_FRAGMENT_TYPES: Final = frozenset({"paratext", "peer-review", "supplementary-materials"})
_SIMPLE_KINDS: Final[dict[str, WorkKind]] = {
    "preprint": WorkKind.PREPRINT,
    "book-chapter": WorkKind.BOOK_CHAPTER,
    "book": WorkKind.BOOK,
    "dissertation": WorkKind.THESIS,
    "report": WorkKind.REPORT,
    "dataset": WorkKind.DATASET,
    "standard": WorkKind.STANDARD,
    "retraction": WorkKind.NOTICE,
    "erratum": WorkKind.NOTICE,
}
_ARTICLE_KINDS: Final[dict[str, WorkKind]] = {
    "journal": WorkKind.JOURNAL_ARTICLE,
    "conference": WorkKind.PROCEEDINGS_ARTICLE,
    "repository": WorkKind.PREPRINT,
}
_LINK_TYPES: Final[dict[str, UpdateType]] = {
    "retraction": UpdateType.RETRACTION,
    "withdrawal": UpdateType.WITHDRAWAL,
    "removal": UpdateType.REMOVAL,
}


def openalex_work_kind(work_type: str | None, source_type: str | None) -> tuple[WorkKind, tuple[str, ...]]:
    """``normalize.provider_kind@1`` for OpenAlex (VERIFICATION_PROTOCOL.md section 8.7).

    Returns the work kind and the flags it implies (``fragment_or_container``)."""
    if work_type is None:
        return WorkKind.OTHER, ()
    if work_type == "article":
        return _ARTICLE_KINDS.get(source_type or "", WorkKind.OTHER), ()
    if work_type in _FRAGMENT_TYPES:
        return WorkKind.OTHER, ("fragment_or_container",)
    return _SIMPLE_KINDS.get(work_type, WorkKind.OTHER), ()


def openalex_title_filter(title: str) -> str:
    """The ``title.search`` filter value sent for ``title`` (VERIFICATION_PROTOCOL.md 8.1).

    Literal upper-case ``AND``/``OR``/``NOT`` would be boolean operators, and ``,`` ``|`` ``:``
    are filter syntax; the search ignores punctuation, so they become spaces."""
    text = _OPERATOR_RE.sub(lambda m: m.group(1).lower(), title)
    text = _FILTER_SYNTAX_RE.sub(" ", text)
    text = " ".join(text.split())
    return text.lstrip("!").strip()


def _header_number(response: HttpResponse, name: str) -> float | None:
    raw = response.header(name)
    if raw is None:
        return None
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class _Drift(Exception):
    """The body does not have the documented shape (=> UNAVAILABLE(unexpected_response))."""


# --------------------------------------------------------------------------- JSON access
@dataclass
class _Reader:
    """Typed access to a JSON object that records the JSONPath of every value it uses."""

    paths: set[str] = field(default_factory=set)

    def opt_str(self, obj: dict[str, Any], key: str, path: str) -> str | None:
        value = obj.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            raise _Drift(f"{path}.{key} is not a string")
        text = " ".join(value.split())
        if not text:
            return None
        self.paths.add(f"{path}.{key}")
        return text

    def opt_int(self, obj: dict[str, Any], key: str, path: str) -> int | None:
        value = obj.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise _Drift(f"{path}.{key} is not an integer")
        self.paths.add(f"{path}.{key}")
        return value

    def opt_bool(self, obj: dict[str, Any], key: str, path: str) -> bool:
        value = obj.get(key)
        if value is None:
            return False
        if not isinstance(value, bool):
            raise _Drift(f"{path}.{key} is not a boolean")
        self.paths.add(f"{path}.{key}")
        return value

    @staticmethod
    def opt_obj(obj: dict[str, Any], key: str, path: str) -> dict[str, Any] | None:
        value = obj.get(key)
        if value is None:
            return None
        if not isinstance(value, dict):
            raise _Drift(f"{path}.{key} is not an object")
        return value

    @staticmethod
    def opt_list(obj: dict[str, Any], key: str, path: str) -> list[Any]:
        value = obj.get(key)
        if value is None:
            return []
        if not isinstance(value, list):
            raise _Drift(f"{path}.{key} is not a list")
        return value


def _as_obj(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _Drift(f"{path} is not an object")
    return value


#: OpenAlex source types of a preprint server.
_REPOSITORY_SOURCE_TYPES: Final = frozenset({"repository"})


def mixed_versions(doi: str | None, container: str | None, source_type: str | None) -> bool:
    """``openalex.mixed_versions@1``: the work's DOI is an arXiv DOI (``10.48550/arxiv.``) but
    its primary location is a named source that is not a repository or a preprint venue (an
    ICLR paper whose OpenAlex work carries the arXiv DOI)."""
    if doi is None or not doi.startswith(ARXIV_DOI_PREFIX) or not container:
        return False
    if source_type in _REPOSITORY_SOURCE_TYPES:
        return False
    return not is_preprint_venue(container, TitleSource.PLAIN)


#: OpenAlex source types that publish a work (a location in one of them gives the venue).
_VENUE_SOURCE_TYPES: Final = frozenset({"journal", "conference", "book series", "ebook platform"})
#: OpenAlex source types whose name is a catalogue, never a venue.
_PLATFORM_SOURCE_TYPES: Final = frozenset({"ebook platform"})
#: Flag of a record whose container title is an e-book platform's name.
PLATFORM_VENUE_FLAG: Final = "openalex.platform_venue"


def _published_location(rd: _Reader, obj: dict[str, Any], path: str) -> tuple[dict[str, Any], str] | None:
    """The source of the first location (in OpenAlex's order) whose source is a journal,
    conference or book source, with its JSON path; ``None`` when every location is a
    repository or has no source."""
    for i, item in enumerate(rd.opt_list(obj, "locations", path)):
        lpath = f"{path}.locations[{i}]"
        location = _as_obj(item, lpath)
        source = rd.opt_obj(location, "source", lpath)
        if source is None:
            continue
        spath = f"{lpath}.source"
        if rd.opt_str(source, "type", spath) in _VENUE_SOURCE_TYPES:
            return source, spath
    return None


def _doi_of(url: str | None) -> str | None:
    return None if url is None else clean_doi(url)


def _orcid(value: str | None) -> str | None:
    if value is None:
        return None
    match = _ORCID_RE.search(value.strip().rstrip("/"))
    return match.group(1) if match else None


def _date_year(date: str | None) -> int | None:
    match = _DATE_RE.match(date or "")
    return int(match.group(1)) if match else None


def _issued(year: int | None, date: str | None) -> DateParts | None:
    if year is None or not 1 <= year <= 9999:
        return None
    match = _DATE_RE.match(date or "")
    if match and int(match.group(1)) == year:
        month, day = int(match.group(2)), int(match.group(3))
        if 1 <= month <= 12 and 1 <= day <= 31:
            return DateParts(year=year, month=month, day=day)
    return DateParts(year=year)


@dataclass(frozen=True)
class _Mapped:
    """One mapped work: the record (pending evidence) and the identifiers it can be found by."""

    build: Callable[[EvidenceRef], ProviderRecord]
    paths: tuple[str, ...]
    match_dois: frozenset[str]


def _map_work(work: Any, path: str) -> _Mapped:
    """Map one OpenAlex work object (at JSONPath ``path``). Raises :class:`_Drift`."""
    obj = _as_obj(work, path)
    rd = _Reader()
    raw_id = rd.opt_str(obj, "id", path)
    work_id = normalize_openalex(raw_id) if raw_id and raw_id.startswith(_WORK_URL_PREFIX) else None
    if work_id is None:
        raise _Drift(f"{path}.id is not an OpenAlex work id")
    doi = _doi_of(rd.opt_str(obj, "doi", path))
    title = rd.opt_str(obj, "title", path)
    if title is None:
        title = rd.opt_str(obj, "display_name", path)
    alternates: list[str] = []
    for i, alt in enumerate(rd.opt_list(obj, "alternate_titles", path)):
        if not isinstance(alt, str):
            raise _Drift(f"{path}.alternate_titles[{i}] is not a string")
        text = " ".join(alt.split())
        if text and text != title and text not in alternates:
            alternates.append(text)
            rd.paths.add(f"{path}.alternate_titles[*]")
    year = rd.opt_int(obj, "publication_year", path)
    date = rd.opt_str(obj, "publication_date", path)
    years = {y for y in (year, _date_year(date)) if y is not None and 1 <= y <= 9999}
    work_type = rd.opt_str(obj, "type", path)

    authors: list[Person] = []
    for i, item in enumerate(rd.opt_list(obj, "authorships", path)):
        apath = f"{path}.authorships[{i}]"
        authorship = _as_obj(item, apath)
        author = rd.opt_obj(authorship, "author", apath) or {}
        name = rd.opt_str(authorship, "raw_author_name", apath)
        if name is None:
            name = rd.opt_str(author, "display_name", f"{apath}.author")
        if name is None:
            continue
        person = person_from_display(name)
        if person is None:
            continue
        orcid = _orcid(rd.opt_str(author, "orcid", f"{apath}.author"))
        if orcid is not None and person.literal is None and not person.is_others:
            person = person.model_copy(update={"orcid": orcid})
        authors.append(person)
    truncated = rd.opt_bool(obj, "is_authors_truncated", path)

    primary = rd.opt_obj(obj, "primary_location", path) or {}
    ppath = f"{path}.primary_location"
    source = rd.opt_obj(primary, "source", ppath) or {}
    spath = f"{ppath}.source"
    source_type = rd.opt_str(source, "type", spath)
    primary_name = rd.opt_str(source, "display_name", spath)
    if source_type in _REPOSITORY_SOURCE_TYPES and not (
        primary_name and is_preprint_venue(primary_name, TitleSource.PLAIN)
    ):
        # ``openalex.repository_location@1``: the primary location is a repository copy (a
        # deposit in a university archive or a digital library, not a preprint server); the
        # work's venue is that of its first location in a journal, conference or book source,
        # if any. A repository's name is never the venue, nor its host the publisher.
        published = _published_location(rd, obj, path)
        source = {}
        if published is not None:
            source, spath = published
            source_type = rd.opt_str(source, "type", spath)
    container = rd.opt_str(source, "display_name", spath)
    publisher = rd.opt_str(source, "host_organization_name", spath)
    issns: list[str] = []
    for i, raw_issn in enumerate(rd.opt_list(source, "issn", spath)):
        if not isinstance(raw_issn, str):
            raise _Drift(f"{spath}.issn[{i}] is not a string")
        canonical = normalize_issn(raw_issn).issn
        if canonical is not None:
            issns.append(canonical)
            rd.paths.add(f"{spath}.issn[*]")

    biblio = rd.opt_obj(obj, "biblio", path) or {}
    bpath = f"{path}.biblio"
    volume = rd.opt_str(biblio, "volume", bpath)
    issue = rd.opt_str(biblio, "issue", bpath)
    first_page = rd.opt_str(biblio, "first_page", bpath)
    last_page = rd.opt_str(biblio, "last_page", bpath)
    if first_page and last_page and first_page != last_page:
        pages: str | None = f"{first_page}-{last_page}"
    else:
        pages = first_page or last_page

    ids = rd.opt_obj(obj, "ids", path) or {}
    ipath = f"{path}.ids"
    pmid_raw = rd.opt_str(ids, "pmid", ipath)
    pmcid_raw = rd.opt_str(ids, "pmcid", ipath)
    arxiv_raw = rd.opt_str(ids, "arxiv", ipath)
    arxiv = normalize_arxiv(arxiv_raw) if arxiv_raw else None
    if arxiv is None and doi is not None:
        arxiv = arxiv_from_doi(doi)

    kind, kind_flags = openalex_work_kind(work_type, source_type)
    flags = set(kind_flags)
    if container is not None and source_type in _PLATFORM_SOURCE_TYPES:
        # an e-book platform ("Springer eBooks", "Oxford University Press eBooks") is the
        # publisher's catalogue, not the book or series a work appeared in: the name is kept
        # for matching but flagged, so it is never taken for the work's venue
        flags.add(PLATFORM_VENUE_FLAG)
    if rd.opt_bool(obj, "is_retracted", path):
        flags.add("is_retracted")
    if rd.opt_bool(obj, "is_pulled", path):
        flags.add("is_pulled")

    notices: list[tuple[UpdateType, str | None, str | None]] = []
    for i, item in enumerate(rd.opt_list(obj, "pull_notice_works", path)):
        npath = f"{path}.pull_notice_works[{i}]"
        notice = _as_obj(item, npath)
        link = rd.opt_str(notice, "link_type", npath)
        notice_id_raw = rd.opt_str(notice, "id", npath)
        notice_id = normalize_openalex(notice_id_raw) if notice_id_raw else None
        notice_doi = _doi_of(rd.opt_str(notice, "doi", npath))
        notices.append((_LINK_TYPES.get(link or "", UpdateType.OTHER), notice_doi, notice_id))

    match_dois = {doi} if doi is not None else set()
    links: dict[tuple[IdentifierType, str], str] = {}
    if mixed_versions(doi, container, source_type):
        # The work's DOI is the arXiv DOI of its preprint location while its primary location
        # is a published venue: the record holds two versions. The preprint identifiers are
        # then a location (a version link), not the identity of the record, so the record
        # never stands for the preprint (VERIFICATION_PROTOCOL.md section 1.3).
        assert doi is not None
        links[(IdentifierType.DOI, doi)] = f"{path}.doi"
        if arxiv is not None:
            links[(IdentifierType.ARXIV, arxiv.base)] = f"{ipath}.arxiv" if arxiv_raw else f"{path}.doi"
        doi = None
        arxiv = None
        flags.add("openalex.preprint_doi_moved")
    own: set[tuple[IdentifierType, str]] = set()
    if doi is not None:
        own.add((IdentifierType.DOI, doi))
    if arxiv is not None:
        own.add((IdentifierType.ARXIV, arxiv.base))
    for i, item in enumerate(rd.opt_list(obj, "locations", path)):
        lpath = f"{path}.locations[{i}]"
        location = _as_obj(item, lpath)
        loc_doi = _doi_of(rd.opt_str(location, "doi", lpath))
        if loc_doi is not None:
            match_dois.add(loc_doi)
        if rd.opt_obj(location, "source", lpath) is None:
            continue  # low-trust location (docs/research/03 section 1.2): never a version link
        targets: list[tuple[IdentifierType, str, str]] = []
        if loc_doi is not None:
            targets.append((IdentifierType.DOI, loc_doi, f"{lpath}.doi"))
        loc_id = rd.opt_str(location, "id", lpath)
        oai = _ARXIV_LOCATION_RE.match(loc_id or "")
        loc_arxiv = normalize_arxiv(oai.group(1)) if oai else None
        if loc_arxiv is not None:
            targets.append((IdentifierType.ARXIV, loc_arxiv.base, f"{lpath}.id"))
        for id_type, value, vpath in targets:
            if (id_type, value) not in own and (id_type, value) not in links:
                links[(id_type, value)] = vpath

    identifiers = IdentifierSet(
        doi=doi,
        arxiv=arxiv.base if arxiv else None,
        arxiv_version=arxiv.version if arxiv else None,
        issn=tuple(issns),
        pmid=normalize_pmid(pmid_raw) if pmid_raw else None,
        pmcid=normalize_pmcid(pmcid_raw) if pmcid_raw else None,
        openalex=work_id,
    )
    paths = tuple(sorted(rd.paths))

    def build(ref: EvidenceRef) -> ProviderRecord:
        relations = sorted(
            (
                Relation(
                    type="location",
                    target=Identifier(type=t, value=v),
                    evidence=ref.model_copy(update={"json_paths": (p,)}),
                )
                for (t, v), p in links.items()
            ),
            key=relation_sort_key,
        )
        seen: set[tuple[str, str, str]] = set()
        updates: list[UpdateNotice] = []
        for update_type, notice_doi, notice_id in notices:
            key = (update_type.value, notice_doi or notice_id or "", "openalex")
            if key in seen:
                continue
            seen.add(key)
            updates.append(
                UpdateNotice(
                    type=update_type,
                    notice_doi=notice_doi,
                    source="openalex",
                    record_id=notice_id,
                    evidence=ref,
                )
            )
        return ProviderRecord(
            provider=OpenAlexProvider.name,
            provider_record_id=work_id,
            identifiers=identifiers,
            title=title,
            authors=tuple(authors),
            authors_truncated=truncated,
            issued=_issued(year, date),
            year_set=tuple(sorted(years)),
            alternate_titles=tuple(alternates),
            container_title=container,
            volume=volume,
            issue=issue,
            pages=pages,
            publisher=publisher,
            work_kind=kind,
            provider_type=work_type,
            relations=tuple(relations),
            updates=tuple(sorted(updates, key=update_sort_key)),
            flags=tuple(sorted(flags)),
            evidence=ref,
        )

    return _Mapped(build=build, paths=paths, match_dois=frozenset(match_dois))


# --------------------------------------------------------------------------- the provider
class OpenAlexProvider(Provider):
    """OpenAlex (CC0). Search registry; DOI singletons are free, searches are metered."""

    name: ClassVar[str] = "openalex"
    adapter_version: ClassVar[str] = "1.0.0"

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            name=self.name,
            adapter_version=self.adapter_version,
            role=ProviderRole.SEARCH_REGISTRY,
            lookup_id_types=(IdentifierType.DOI, IdentifierType.OPENALEX),
            supports_search=True,
            search_fields=(QueryField.TITLE,),
            search_rows=10,
            max_pages=1,
            max_batch=MAX_BATCH,
            batch_absence_means="unknown",
            response_headers_read=("content-type", BUDGET_HEADER, COST_REQUIRED_HEADER),
            key_requirement="optional",
            rate_limit=RateLimitPolicy(
                min_interval_ms=200,
                max_concurrency=1,
                header_rules=(
                    RateHeaderRule(
                        header=BUDGET_HEADER, meaning="remaining", action="budget_exhausted", threshold=0
                    ),
                    RateHeaderRule(header=COST_HEADER, meaning="cost", action="budget_exhausted"),
                    RateHeaderRule(header=COST_REQUIRED_HEADER, meaning="cost", action="budget_exhausted"),
                ),
                budget_scope="list",
            ),
            provides_relations=True,
            provides_retractions=True,
            data_license="CC0",
            terms_url="https://help.openalex.org/access/pricing",
        )

    # ------------------------------------------------------------------ requests
    def _credentials(self) -> tuple[Credential, ...]:
        if not self.context.has_api_key:
            return ()
        return (
            Credential(slot="api_key", placement="header", name="authorization", template="Bearer {value}"),
        )

    def _request(
        self, path: str, params: tuple[tuple[str, str], ...], queries: tuple[OutboundQuery, ...]
    ) -> HttpRequest:
        return HttpRequest(
            provider=self.name,
            url=f"{API_BASE}{path}",
            params=params,
            headers=(("accept", "application/json"),),
            credentials=self._credentials(),
            timeout_s=self.context.timeout_s,
            queries=queries,
        )

    def singleton_request(self, query: OutboundQuery) -> HttpRequest:
        """``/works/doi:{doi}`` or ``/works/W…`` with the fixed ``select``."""
        identifier = query.identifier
        if identifier is None:
            raise ValueError("a singleton lookup needs an identifier")
        if identifier.type is IdentifierType.DOI:
            path = "/works/doi:" + quote(identifier.value, safe=_PATH_SAFE)
        elif identifier.type is IdentifierType.OPENALEX:
            path = f"/works/{identifier.value}"
        else:
            raise ValueError(f"openalex cannot look up {identifier.type.value} identifiers")
        return self._request(path, (("select", _SELECT),), (query,))

    def batch_request(self, queries: tuple[OutboundQuery, ...]) -> HttpRequest:
        """``/works?filter=doi:a|b|…`` for sorted, distinct DOIs (one query per DOI)."""
        dois = [q.identifier.value for q in queries if q.identifier is not None]
        params = (
            ("filter", "doi:" + "|".join(dois)),
            ("include_pulled", "true"),
            ("per_page", str(MAX_BATCH)),
            ("select", _SELECT),
        )
        return self._request("/works", params, queries)

    def search_request(self, query: OutboundQuery) -> HttpRequest:
        """``/works?filter=title.search:<title>&include_pulled=true`` (title only)."""
        if query.title is None:
            raise ValueError("a search needs a title")
        rows = self.context.search_rows or self.capabilities().search_rows
        params = (
            ("filter", "title.search:" + openalex_title_filter(query.title)),
            ("include_pulled", "true"),
            ("per_page", str(rows)),
            ("select", _SELECT),
        )
        return self._request("/works", params, (query,))

    # ------------------------------------------------------------------ entry points
    def _lookup_query(self, identifier: Identifier) -> OutboundQuery:
        return OutboundQuery(provider=self.name, mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=identifier)

    def _unsupported(self, query: OutboundQuery, message: str) -> ProviderCall:
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=Outcome.UNAVAILABLE,
                unavailable_reason=UnavailableReason.UNSUPPORTED,
                message=message,
            )
        )

    def lookup_by_id(self, identifier: Identifier) -> ProviderCall:
        query = self._lookup_query(identifier)
        if identifier.type not in (IdentifierType.DOI, IdentifierType.OPENALEX):
            return self._unsupported(query, f"openalex does not look up {identifier.type.value} identifiers")
        request = self.singleton_request(query)
        answer = self.send_or_unavailable(query, request)
        if isinstance(answer, ProviderCall):
            return answer
        return self._map_singleton(query, request, answer)

    def search(self, query: OutboundQuery) -> ProviderCall:
        if query.title is None or query.title_confidence is None:
            return self._unsupported(query, "openalex searches need a title")
        sent = OutboundQuery(
            provider=self.name,
            mode=query.mode,
            title=query.title,
            title_confidence=query.title_confidence,
            title_reasons=query.title_reasons,
        )
        if not openalex_title_filter(sent.title or ""):
            return self._unsupported(sent, "the title has no searchable words")
        request = self.search_request(sent)
        answer = self.send_or_unavailable(sent, request)
        if isinstance(answer, ProviderCall):
            return answer
        return self._map_search(sent, request, answer)

    def lookup_batch(self, identifiers: tuple[Identifier, ...]) -> tuple[ProviderCall, ...]:
        """DOIs: sorted, de-duplicated, chunked by 100 into ``filter=doi:`` requests; a DOI the
        answer does not contain is looked up singly. Other identifiers: singleton lookups.
        Output order == input order."""
        batchable = sorted(
            {
                i.value
                for i in identifiers
                if i.type is IdentifierType.DOI and _UNBATCHABLE_RE.search(i.value) is None
            }
        )
        calls: dict[tuple[IdentifierType, str], ProviderCall] = {}
        for start in range(0, len(batchable), MAX_BATCH):
            chunk = batchable[start : start + MAX_BATCH]
            if len(chunk) == 1:
                continue  # a single DOI is a (free) singleton lookup
            calls.update(self._lookup_chunk(chunk))
        out: list[ProviderCall] = []
        for identifier in identifiers:
            key = (identifier.type, identifier.value)
            if key not in calls:
                calls[key] = self.lookup_by_id(identifier)
            out.append(calls[key])
        return tuple(out)

    def _lookup_chunk(self, chunk: Sequence[str]) -> dict[tuple[IdentifierType, str], ProviderCall]:
        queries = tuple(self._lookup_query(Identifier(type=IdentifierType.DOI, value=d)) for d in chunk)
        request = self.batch_request(queries)
        out: dict[tuple[IdentifierType, str], ProviderCall] = {}
        answer = self.send_or_unavailable(queries[0], request)
        if isinstance(answer, ProviderCall):
            for q in queries:
                out[(IdentifierType.DOI, q.identifier.value if q.identifier else "")] = ProviderCall(
                    result=answer.result.model_copy(update={"query": q}), evidence=answer.evidence
                )
            return out
        reason, works = self._list_body(answer)
        if reason is not None or works is None:
            ev = self._evidence(
                request,
                answer,
                Outcome.UNAVAILABLE,
                unavailable_reason=reason or UnavailableReason.UNEXPECTED_RESPONSE,
            )
            for q in queries:
                out[(IdentifierType.DOI, q.identifier.value if q.identifier else "")] = self._call(
                    q, Outcome.UNAVAILABLE, (ev,), reason=ev.unavailable_reason
                )
            return out
        mapped = works
        oql = self._oql(answer)
        for q in queries:
            doi = q.identifier.value if q.identifier else ""
            hits = [(i, m) for i, m in enumerate(mapped) if doi in m.match_dois]
            if not hits:
                continue  # absence is never NOT_FOUND: re-tried singly by the caller
            paths = tuple(sorted({p for _, m in hits for p in m.paths}))
            ev = self._evidence(
                request, answer, Outcome.FOUND, json_paths_used=paths, query_interpretation=oql
            )
            records = tuple(
                m.build(EvidenceRef(evidence_id=ev.evidence_id, provider=self.name, json_paths=m.paths))
                for _, m in hits
            )
            out[(IdentifierType.DOI, doi)] = self._call(q, Outcome.FOUND, (ev,), records=records)
        return out

    # ------------------------------------------------------------------ mapping
    def _evidence(
        self, request: HttpRequest, response: HttpResponse, outcome: Outcome, **fields: Any
    ) -> Evidence:
        exchange = exchange_for_response(request, response)
        return Evidence.build(
            kind=EvidenceKind.HTTP,
            provider=self.name,
            adapter_version=self.adapter_version,
            request_fingerprint=exchange.request_fingerprint,
            exchange_id=exchange.exchange_id,
            method=request.method,
            sanitized_url=exchange.sanitized_url,
            http_status=response.status,
            outcome=outcome,
            response_sha256=response.body_sha256(),
            response_media_type=response.header("content-type"),
            response_size=len(response.body),
            retrieved_at=response.retrieved_at,
            **fields,
        )

    def _call(
        self,
        query: OutboundQuery,
        outcome: Outcome,
        evidence: tuple[Evidence, ...],
        *,
        reason: UnavailableReason | None = None,
        records: tuple[ProviderRecord, ...] = (),
    ) -> ProviderCall:
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=outcome,
                unavailable_reason=reason,
                records=records,
                evidence_ids=tuple(e.evidence_id for e in evidence),
                message=reason.value if reason is not None else None,
            ),
            evidence=evidence,
        )

    def _unavailable(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, reason: UnavailableReason
    ) -> ProviderCall:
        ev = self._evidence(request, response, Outcome.UNAVAILABLE, unavailable_reason=reason)
        return self._call(query, Outcome.UNAVAILABLE, (ev,), reason=reason)

    @staticmethod
    def _json(response: HttpResponse) -> Any:
        ctype = (response.header("content-type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise _Drift(f"content-type {ctype!r}")
        try:
            return json.loads(response.body)
        except (ValueError, UnicodeDecodeError):
            raise _Drift("body is not JSON") from None

    def _status_reason(self, response: HttpResponse) -> UnavailableReason | None:
        """The generic status mapping, with OpenAlex's budget answer told apart from a 429."""
        reason = default_http_outcome(response)[1]
        if reason is UnavailableReason.RATE_LIMITED and self._budget_spent(response):
            return UnavailableReason.BUDGET_EXHAUSTED
        return reason

    def _budget_spent(self, response: HttpResponse) -> bool:
        """``openalex.budget_answer@1``: the 429 is the daily budget refusal."""
        remaining = _header_number(response, BUDGET_HEADER)
        if remaining is not None:
            if remaining <= 0:
                return True
            required = _header_number(response, COST_REQUIRED_HEADER)
            if required is not None and remaining < required:
                return True
        try:
            body = self._json(response)
        except _Drift:
            return False
        return isinstance(body, dict) and body.get("reason") == "daily_budget"

    def _map_singleton(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse
    ) -> ProviderCall:
        reason = self._status_reason(response)
        if reason is not None:
            return self._unavailable(query, request, response, reason)
        if response.status == 404:
            try:
                body = self._json(response)
            except _Drift:
                body = None
            if isinstance(body, dict) and body.get("error") == "Not Found":
                ev = self._evidence(
                    request,
                    response,
                    Outcome.NOT_FOUND,
                    not_found_rule=NOT_FOUND_SINGLETON,
                    json_paths_used=("$.error",),
                )
                return self._call(query, Outcome.NOT_FOUND, (ev,))
            return self._unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
        if response.status != 200:
            return self._unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
        try:
            mapped = _map_work(self._json(response), "$")
            if query.identifier is not None and not self._answers(query.identifier, mapped):
                raise _Drift("the work does not carry the requested identifier")
        except _Drift:
            return self._unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
        ev = self._evidence(request, response, Outcome.FOUND, json_paths_used=mapped.paths)
        record = mapped.build(
            EvidenceRef(evidence_id=ev.evidence_id, provider=self.name, json_paths=mapped.paths)
        )
        return self._call(query, Outcome.FOUND, (ev,), records=(record,))

    @staticmethod
    def _answers(identifier: Identifier, mapped: _Mapped) -> bool:
        if identifier.type is IdentifierType.DOI:
            # the singleton resolves location DOIs too; any DOI of the work is an answer
            return identifier.value in mapped.match_dois or not mapped.match_dois
        return True

    def _list_body(self, response: HttpResponse) -> tuple[UnavailableReason | None, list[_Mapped] | None]:
        reason = self._status_reason(response)
        if reason is not None:
            return reason, None
        if response.status != 200:
            return UnavailableReason.UNEXPECTED_RESPONSE, None
        try:
            body = _as_obj(self._json(response), "$")
            results = body.get("results")
            if not isinstance(results, list):
                raise _Drift("$.results is not a list")
            _as_obj(body.get("meta"), "$.meta")
            return None, [_map_work(w, f"$.results[{i}]") for i, w in enumerate(results)]
        except _Drift:
            return UnavailableReason.UNEXPECTED_RESPONSE, None

    @staticmethod
    def _meta(response: HttpResponse) -> dict[str, Any]:
        try:
            body = json.loads(response.body)
        except (ValueError, UnicodeDecodeError):
            return {}
        meta = body.get("meta") if isinstance(body, dict) else None
        return meta if isinstance(meta, dict) else {}

    def _oql(self, response: HttpResponse) -> str | None:
        x_query = self._meta(response).get("x_query")
        oql = x_query.get("oql") if isinstance(x_query, dict) else None
        return oql if isinstance(oql, str) and oql else None

    def _map_search(self, query: OutboundQuery, request: HttpRequest, response: HttpResponse) -> ProviderCall:
        reason, works = self._list_body(response)
        if reason is not None or works is None:
            return self._unavailable(
                query, request, response, reason or UnavailableReason.UNEXPECTED_RESPONSE
            )
        meta = self._meta(response)
        oql = self._oql(response)
        if not works:
            if meta.get("timed_out") is True:
                return self._unavailable(query, request, response, UnavailableReason.TIMEOUT)
            count = meta.get("count")
            if count != 0:
                return self._unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
            ev = self._evidence(
                request,
                response,
                Outcome.NOT_FOUND,
                not_found_rule=SEARCH_NO_RESULTS,
                json_paths_used=("$.meta.count", "$.results"),
                query_interpretation=oql,
            )
            return self._call(query, Outcome.NOT_FOUND, (ev,))
        paths = tuple(sorted({p for m in works for p in m.paths}))
        ev = self._evidence(request, response, Outcome.FOUND, json_paths_used=paths, query_interpretation=oql)
        records = tuple(
            m.build(EvidenceRef(evidence_id=ev.evidence_id, provider=self.name, json_paths=m.paths))
            for m in works
        )
        return self._call(query, Outcome.FOUND, (ev,), records=records)
