"""Semantic Scholar Academic Graph API: paper by id, ``/paper/search/match`` and ``POST
/paper/batch``. Works with or without a key; without one it is slow and low priority.

Requests (docs/research/03 section 2):

* **Lookup** ``GET https://api.semanticscholar.org/graph/v1/paper/{id}?fields=<FIELDS>``
  where ``{id}`` is ``DOI:<doi>``, ``ARXIV:<id>``, ``PMID:<n>``, ``PMCID:<n>``,
  ``CorpusId:<n>`` or the 40-hex paper id (:func:`paper_id`). The id is a percent-encoded
  path segment.
* **Batch** ``POST https://api.semanticscholar.org/graph/v1/paper/batch?fields=<FIELDS>``
  with the JSON body ``{"ids": [...]}`` (sorted, de-duplicated, at most :data:`MAX_BATCH`
  ids). The answer is an array aligned with ``ids``; ``null`` marks an id S2 did not
  resolve. A ``null`` is **not** a non-existence fact (``batch_absence_means =
  "unknown"``): that id is looked up singly, which can give the documented 404.
* **Search** ``GET https://api.semanticscholar.org/graph/v1/paper/search/match?query=
  <title>&fields=<FIELDS>``. Only the title is sent (:func:`match_query`: hyphens and
  dashes become spaces, as S2 does not match hyphenated terms). No ``year`` or ``venue``
  filters: those are exactly the values that may be wrong in a citation (docs/research/03 section
  2.4). The answer is the single best hit; ``matchScore`` is not used (CiteProof re-scores
  locally).
* **Credentials** are slots, never values: ``x-api-key`` (header) only when the user
  configured a key. Without a key S2 shares one global pool and answers 429 most of the
  time (docs/research/03 section 2.2), so the keyless pacing is slow (one request per 3 s, at most
  two retries); with a key it is the introductory 1 request/s.

Outcomes (tri-state, ``providers/base.py``):

* 200 JSON paper object (lookup) or ``{"data": [paper]}`` (match) or an aligned array
  (batch): FOUND.
* 404 JSON ``{"error": "Paper with id <id> not found"}`` on a lookup: NOT_FOUND under
  ``semanticscholar.404_paper@1``. S2 has real coverage gaps (docs/research/03 correction
  3), so this is a coverage fact for S2 only and never a fabrication signal by itself.
* 404 JSON ``{"error": "Title match not found"}`` on a match search: NOT_FOUND under
  ``semanticscholar.404_title_match@1`` (an answered search without a candidate).
* 429 (``{"message": "Too Many Requests ...", "code": "429"}``, no Retry-After), 5xx,
  401, 403, 3xx, 202: :func:`~citeproof.providers.base.default_http_outcome`.
* An HTML page on a 2xx: UNAVAILABLE(anti_bot). Any other 404, a 400 (``{"error":
  ...}``), unparseable JSON or an unexpected schema: UNAVAILABLE(unexpected_response).

Mapping (``normalize.provider_kind@1``, S2 row in VERIFICATION_PROTOCOL.md): titles
and names are kept as reported (only :func:`~citeproof.core.normalize.text.clean`). S2
titles are often case-mangled and given names abbreviated (docs/research/03 section 2.3), so S2 is
used for existence, identifiers and year/venue corroboration. S2 has no retraction field
and no relations. ``externalIds`` fill the identifier set (DOI, arXiv, PMID, PMCID, DBLP,
CorpusId) next to the paper id. The year set holds ``year`` and the year of
``publicationDate``. Attribution "Data from Semantic Scholar" is required
(``attribution_required``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final
from urllib.parse import quote

from citeproof.core.normalize.identifiers import (
    clean_doi,
    normalize_arxiv,
    normalize_dblp,
    normalize_pmcid,
    normalize_pmid,
    normalize_s2,
    normalize_s2_corpus,
)
from citeproof.core.normalize.names import person_from_display
from citeproof.core.normalize.text import clean
from citeproof.model.enums import (
    EvidenceKind,
    IdentifierType,
    Outcome,
    ProviderRole,
    QueryField,
    RetrievalMode,
    UnavailableReason,
    WorkKind,
)
from citeproof.model.evidence import Evidence, EvidenceRef
from citeproof.model.identifiers import Identifier, IdentifierSet
from citeproof.model.person import Person
from citeproof.model.provider import LookupResult, OutboundQuery, ProviderRecord
from citeproof.model.record import DateParts
from citeproof.providers.base import (
    Provider,
    ProviderCall,
    ProviderCapabilities,
    RateLimitPolicy,
    default_http_outcome,
)
from citeproof.providers.transport import Credential, HttpRequest, HttpResponse, exchange_for_response

__all__ = [
    "API_BASE",
    "FIELDS",
    "LOOKUP_ID_TYPES",
    "LOOKUP_NOT_FOUND_RULE",
    "MAX_BATCH",
    "SEARCH_NOT_FOUND_RULE",
    "SemanticScholarProvider",
    "match_query",
    "paper_id",
    "s2_work_kind",
]

API_BASE: Final = "https://api.semanticscholar.org/graph/v1"
LOOKUP_NOT_FOUND_RULE: Final = "semanticscholar.404_paper@1"
SEARCH_NOT_FOUND_RULE: Final = "semanticscholar.404_title_match@1"
#: Documented limit of ``POST /paper/batch`` (docs/research/03 section 2.6).
MAX_BATCH: Final = 500

#: The fixed ``fields`` list (every field the mapping reads, nothing else: no abstract, no
#: tldr, no citation data).
FIELDS: Final[tuple[str, ...]] = (
    "authors",
    "corpusId",
    "externalIds",
    "journal",
    "paperId",
    "publicationDate",
    "publicationTypes",
    "publicationVenue",
    "title",
    "venue",
    "year",
)

#: Identifier types S2 resolves, with the path prefix S2 expects (None: the bare paper id).
_PREFIX: Final[Mapping[IdentifierType, str | None]] = {
    IdentifierType.DOI: "DOI",
    IdentifierType.ARXIV: "ARXIV",
    IdentifierType.PMID: "PMID",
    IdentifierType.PMCID: "PMCID",
    IdentifierType.S2: None,
    IdentifierType.S2_CORPUS: "CorpusId",
}
LOOKUP_ID_TYPES: Final[tuple[IdentifierType, ...]] = tuple(_PREFIX)

#: Path-segment characters left unencoded in an id (``:`` separates prefix and value).
_SAFE: Final = "/()-._~:@!$&'*+="

_LOOKUP_404_RE: Final = re.compile(r"Paper with id .+ not found", re.DOTALL)
_MATCH_404: Final = "Title match not found"
_DASHES_RE: Final = re.compile("[\\-\\u2010\\u2011\\u2012\\u2013\\u2014\\u2015\\u2212]+")
_DATE_RE: Final = re.compile(r"([0-9]{4})(?:-([0-9]{2})(?:-([0-9]{2}))?)?")
_ARXIV_VENUES: Final = frozenset({"arxiv", "arxiv.org"})

_TYPE_KIND: Final[Mapping[str, WorkKind]] = {
    "Book": WorkKind.BOOK,
    "BookSection": WorkKind.BOOK_CHAPTER,
    "Dataset": WorkKind.DATASET,
}
_JOURNAL_TYPES: Final = frozenset(
    {"JournalArticle", "Review", "MetaAnalysis", "CaseReport", "ClinicalTrial", "Study"}
)
_OTHER_TYPES: Final = frozenset({"Editorial", "LettersAndComments", "News"})


# ----------------------------------------------------------------------------- helpers
def paper_id(identifier: Identifier) -> str:
    """The S2 paper-id form of ``identifier`` (``DOI:10.1/x``, ``PMCID:123``, a bare sha).

    Raises ``ValueError`` for identifier types S2 does not resolve."""
    if identifier.type not in _PREFIX:
        raise ValueError(f"semanticscholar does not resolve {identifier.type.value} identifiers")
    prefix = _PREFIX[identifier.type]
    value = identifier.value
    if identifier.type is IdentifierType.PMCID:
        value = value[3:]  # S2 takes the digits of PMC<digits>
    return value if prefix is None else f"{prefix}:{value}"


def match_query(title: str) -> str:
    """The ``query`` of ``/paper/search/match``: the title with dashes as spaces, one line."""
    return " ".join(_DASHES_RE.sub(" ", clean(title)).split())


def s2_work_kind(
    publication_types: Sequence[str], venue_type: str | None, venue_name: str | None
) -> WorkKind:
    """``normalize.provider_kind@1`` for Semantic Scholar (the Semantic Scholar row).

    1. A venue named ``arXiv``/``arXiv.org`` is a preprint (S2 often also says JournalArticle).
    2. ``Book`` -> book, ``BookSection`` -> book_chapter, ``Dataset`` -> dataset (first in
       that order).
    3. ``Conference`` without a journal type -> proceedings_article; a journal type
       (JournalArticle, Review, MetaAnalysis, CaseReport, ClinicalTrial, Study) without
       ``Conference`` -> journal_article; both -> decided by ``publicationVenue.type``
       (``conference`` / ``journal``), else unknown (S2 lists both for many papers).
    4. Only Editorial, LettersAndComments or News -> other; no types at all -> unknown.
    """
    types = {t for t in publication_types if t}
    if venue_name is not None and clean(venue_name).casefold() in _ARXIV_VENUES:
        return WorkKind.PREPRINT
    for t, kind in _TYPE_KIND.items():
        if t in types:
            return kind
    conference = "Conference" in types
    journal = bool(types & _JOURNAL_TYPES)
    vt = (venue_type or "").strip().lower()
    if conference and not journal:
        return WorkKind.PROCEEDINGS_ARTICLE
    if journal and not conference:
        return WorkKind.JOURNAL_ARTICLE
    if conference and journal:
        if vt == "conference":
            return WorkKind.PROCEEDINGS_ARTICLE
        if vt == "journal":
            return WorkKind.JOURNAL_ARTICLE
        return WorkKind.UNKNOWN
    if types & _OTHER_TYPES:
        return WorkKind.OTHER
    return WorkKind.UNKNOWN if not types else WorkKind.OTHER


def _media_type(response: HttpResponse) -> str:
    return (response.header("content-type") or "").split(";")[0].strip().lower()


def _text(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    out = clean(str(value))
    return out or None


def _identifier(kind: IdentifierType, value: str | None) -> Identifier | None:
    if value is None:
        return None
    try:
        return Identifier(type=kind, value=value)
    except ValueError:
        return None


def _date(value: Any) -> DateParts | None:
    """``publicationDate`` (``YYYY-MM-DD``; S2 sometimes gives ``YYYY-MM`` or ``YYYY``)."""
    if not isinstance(value, str):
        return None
    m = _DATE_RE.fullmatch(value.strip())
    if m is None:
        return None
    year = int(m.group(1))
    if not 1 <= year <= 9999:
        return None
    month = int(m.group(2)) if m.group(2) else None
    day = int(m.group(3)) if m.group(3) else None
    if month is None or not 1 <= month <= 12:
        return DateParts(year=year)
    if day is None or not 1 <= day <= 31:
        return DateParts(year=year, month=month)
    return DateParts(year=year, month=month, day=day)


# ----------------------------------------------------------------------------- parsed paper
class _Drift(ValueError):
    """The answer does not have the documented shape (schema drift)."""


@dataclass
class _Paper:
    """One S2 paper parsed from JSON, before its evidence id is known."""

    paper_id: str
    fields: dict[str, Any] = field(default_factory=dict)
    paths: set[str] = field(default_factory=set)

    def record(
        self, provider: str, evidence_id: str, generalize: tuple[str, str] | None = None
    ) -> ProviderRecord:
        paths = self.paths
        if generalize is not None:
            old, new = generalize
            paths = {new + p[len(old) :] if p.startswith(old) else p for p in paths}
        return ProviderRecord(
            provider=provider,
            provider_record_id=self.paper_id,
            evidence=EvidenceRef(evidence_id=evidence_id, provider=provider, json_paths=tuple(sorted(paths))),
            **self.fields,
        )


def _key_path(base: str, key: str) -> str:
    return f"{base}.{key}" if key.isidentifier() else f"{base}['{key}']"


def _parse_paper(obj: Any, base: str) -> _Paper:
    """Parse one paper object. Raises :class:`_Drift` when it lacks a usable paperId."""
    if not isinstance(obj, dict):
        raise _Drift(f"{base} is not an object")
    pid = normalize_s2(obj["paperId"]) if isinstance(obj.get("paperId"), str) else None
    if pid is None:
        raise _Drift(f"{base}.paperId missing or invalid")
    p = _Paper(paper_id=pid)
    p.paths.add(f"{base}.paperId")

    def take(key: str) -> Any:
        if key in obj and obj[key] is not None:
            p.paths.add(_key_path(base, key))
            return obj[key]
        return None

    title = _text(take("title"))

    authors: list[Person] = []
    raw_authors = take("authors")
    if raw_authors is not None and not isinstance(raw_authors, list):
        raise _Drift(f"{base}.authors is not a list")
    for a in raw_authors or ():
        if not isinstance(a, dict):
            raise _Drift(f"{base}.authors[] is not an object")
        name = a.get("name")
        person = person_from_display(name) if isinstance(name, str) else None
        if person is not None:
            authors.append(person)

    # identifiers
    ext = take("externalIds")
    if ext is not None and not isinstance(ext, dict):
        raise _Drift(f"{base}.externalIds is not an object")
    ext = ext or {}

    def ext_str(key: str) -> str | None:
        v = ext.get(key)
        if isinstance(v, bool) or not isinstance(v, (str, int)):
            return None
        return str(v).strip() or None

    raw_corpus = take("corpusId")
    corpus_raw = raw_corpus if raw_corpus is not None else ext.get("CorpusId")
    corpus = (
        normalize_s2_corpus(str(corpus_raw))
        if isinstance(corpus_raw, (int, str)) and not isinstance(corpus_raw, bool)
        else None
    )
    raw_doi = ext_str("DOI")
    doi = clean_doi(raw_doi) if raw_doi else None
    raw_arxiv = ext_str("ArXiv")
    ax = normalize_arxiv(raw_arxiv) if raw_arxiv else None
    raw_pmid = ext_str("PubMed")
    pmid = normalize_pmid(raw_pmid) if raw_pmid else None
    raw_pmc = ext_str("PubMedCentral")
    pmcid = (
        normalize_pmcid(raw_pmc if raw_pmc.upper().startswith("PMC") else f"PMC{raw_pmc}")
        if raw_pmc
        else None
    )
    raw_dblp = ext_str("DBLP")
    dblp = normalize_dblp(raw_dblp) if raw_dblp else None
    identifiers = IdentifierSet(
        s2=pid,
        s2_corpus=corpus,
        doi=doi if _identifier(IdentifierType.DOI, doi) else None,
        arxiv=ax.base if ax is not None and _identifier(IdentifierType.ARXIV, ax.base) else None,
        arxiv_version=ax.version if ax is not None and _identifier(IdentifierType.ARXIV, ax.base) else None,
        pmid=pmid if _identifier(IdentifierType.PMID, pmid) else None,
        pmcid=pmcid if _identifier(IdentifierType.PMCID, pmcid) else None,
        dblp=dblp if _identifier(IdentifierType.DBLP, dblp) else None,
    )

    # dates
    raw_year = take("year")
    year = raw_year if isinstance(raw_year, int) and not isinstance(raw_year, bool) else None
    if raw_year is not None and year is None:
        raise _Drift(f"{base}.year is not an integer")
    date = _date(take("publicationDate"))
    issued = date if date is not None and (year is None or date.year == year) else None
    if issued is None and year is not None and 1 <= year <= 9999:
        issued = DateParts(year=year)
    years = sorted({y for y in (year, date.year if date else None) if y is not None and 1 <= y <= 9999})

    # venue
    journal = take("journal")
    if journal is not None and not isinstance(journal, dict):
        raise _Drift(f"{base}.journal is not an object")
    journal = journal or {}
    venue_obj = take("publicationVenue")
    if venue_obj is not None and not isinstance(venue_obj, dict):
        raise _Drift(f"{base}.publicationVenue is not an object")
    venue_obj = venue_obj or {}
    venue = _text(take("venue"))
    venue_name = _text(venue_obj.get("name"))
    container = _text(journal.get("name")) or venue_name or venue
    alt = venue_obj.get("alternate_names")
    shorts = sorted({t for t in (_text(s) for s in alt) if t}) if isinstance(alt, list) else []

    raw_types = take("publicationTypes")
    if raw_types is not None and not isinstance(raw_types, list):
        raise _Drift(f"{base}.publicationTypes is not a list")
    types = [t.strip() for t in raw_types or () if isinstance(t, str) and t.strip()]

    kind = s2_work_kind(
        types,
        venue_obj.get("type") if isinstance(venue_obj.get("type"), str) else None,
        venue_name or venue or _text(journal.get("name")),
    )
    p.fields = {
        "identifiers": identifiers,
        "title": title,
        "authors": tuple(authors),
        "issued": issued,
        "year_set": tuple(years),
        "container_title": container,
        "short_container_titles": tuple(shorts),
        "volume": _text(journal.get("volume")),
        "pages": _text(journal.get("pages")),
        "work_kind": kind,
        "provider_type": ",".join(types) or None,
    }
    return p


def _contradicts(identifier: Identifier, paper: _Paper) -> bool:
    """True when the record reports a *different* value of the requested identifier type.

    S2 sometimes answers an id with another work: ``PMCID:2323736`` returned the paper whose
    ``externalIds.PubMedCentral`` is ``2140546`` (recorded live, case ``pmcid_mismatch``).
    Such an answer is UNAVAILABLE(unexpected_response), never a FOUND record. A record that
    reports no value of that type is accepted (S2 resolved one of its own aliases)."""
    ids: IdentifierSet = paper.fields["identifiers"]
    reported = getattr(ids, identifier.type.value)
    return reported is not None and reported != identifier.value


def _json(response: HttpResponse) -> Any:
    try:
        return json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _Drift("body is not JSON") from None


def _error_message(response: HttpResponse) -> str | None:
    """``error`` of a JSON ``{"error": "..."}`` answer, else None."""
    if _media_type(response) != "application/json":
        return None
    try:
        data = _json(response)
    except _Drift:
        return None
    if isinstance(data, dict) and set(data) == {"error"} and isinstance(data["error"], str):
        return data["error"].strip()
    return None


# ----------------------------------------------------------------------------- provider
class SemanticScholarProvider(Provider):
    """Semantic Scholar Graph API: lookup by DOI/arXiv/PMID/PMCID/S2 ids, batch, title match."""

    name: ClassVar[str] = "semanticscholar"
    adapter_version: ClassVar[str] = "1"

    def capabilities(self) -> ProviderCapabilities:
        if self.context.has_api_key:
            # introductory key rate: 1 request/s on all endpoints (docs/research/03 section 2.2)
            pacing = RateLimitPolicy(
                min_interval_ms=1100,
                max_concurrency=1,
                max_retries=3,
                backoff_base_ms=2000,
                backoff_cap_ms=30000,
            )
        else:
            # one shared global pool, 429 most of the time and no Retry-After: slow, few retries
            pacing = RateLimitPolicy(
                min_interval_ms=3000,
                max_concurrency=1,
                max_retries=2,
                backoff_base_ms=5000,
                backoff_cap_ms=30000,
            )
        return ProviderCapabilities(
            name=self.name,
            adapter_version=self.adapter_version,
            role=ProviderRole.SEARCH_REGISTRY,
            lookup_id_types=LOOKUP_ID_TYPES,
            supports_search=True,
            search_fields=(QueryField.TITLE,),
            search_rows=1,
            max_pages=1,
            max_batch=MAX_BATCH,
            batch_absence_means="unknown",
            response_headers_read=("content-type",),
            key_requirement="optional",
            rate_limit=pacing,
            provides_relations=False,
            provides_retractions=False,
            data_license="S2 API License Agreement; S2 data under CC BY-NC or ODC-BY (attribution "
            "'Semantic Scholar' required)",
            terms_url="https://www.semanticscholar.org/product/api/license",
            attribution_required=True,
        )

    def _credentials(self) -> tuple[Credential, ...]:
        if self.context.has_api_key:
            return (Credential(slot="api_key", placement="header", name="x-api-key"),)
        return ()

    # ------------------------------------------------------------------ requests
    def lookup_request(self, query: OutboundQuery) -> HttpRequest:
        assert query.identifier is not None
        return HttpRequest(
            provider=self.name,
            url=f"{API_BASE}/paper/{quote(paper_id(query.identifier), safe=_SAFE)}",
            params=(("fields", ",".join(FIELDS)),),
            headers=(("accept", "application/json"),),
            credentials=self._credentials(),
            timeout_s=self.context.timeout_s,
            queries=(query,),
        )

    def batch_request(self, queries: tuple[OutboundQuery, ...]) -> HttpRequest:
        ids = [paper_id(q.identifier) for q in queries if q.identifier is not None]
        body = json.dumps({"ids": ids}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        return HttpRequest(
            provider=self.name,
            method="POST",
            url=f"{API_BASE}/paper/batch",
            params=(("fields", ",".join(FIELDS)),),
            headers=(("accept", "application/json"), ("content-type", "application/json")),
            body=body,
            credentials=self._credentials(),
            timeout_s=self.context.timeout_s,
            queries=queries,
        )

    def search_request(self, query: OutboundQuery) -> HttpRequest:
        return HttpRequest(
            provider=self.name,
            url=f"{API_BASE}/paper/search/match",
            params=(("fields", ",".join(FIELDS)), ("query", match_query(query.title or ""))),
            headers=(("accept", "application/json"),),
            credentials=self._credentials(),
            timeout_s=self.context.timeout_s,
            queries=(query,),
        )

    def _lookup_query(self, identifier: Identifier) -> OutboundQuery:
        return OutboundQuery(provider=self.name, mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=identifier)

    # ------------------------------------------------------------------ calls
    def lookup_by_id(self, identifier: Identifier) -> ProviderCall:
        query = self._lookup_query(identifier)
        if identifier.type not in _PREFIX:
            return self._unsupported(
                query, f"semanticscholar does not resolve {identifier.type.value} identifiers"
            )
        request = self.lookup_request(query)
        sent = self.send_or_unavailable(query, request)
        if isinstance(sent, ProviderCall):
            return sent
        return self._map_single(query, request, sent, search=False)

    def search(self, query: OutboundQuery) -> ProviderCall:
        if query.provider != self.name:
            raise ValueError(f"query for provider {query.provider!r} sent to {self.name!r}")
        if query.mode is not RetrievalMode.SEARCH:
            return self._unsupported(query, "search() needs a search query")
        # only the title is sent (search_fields); surnames and year are compared locally
        sent_query = (
            query
            if not (query.author_surnames or query.year is not None)
            else OutboundQuery.model_validate(query.model_dump() | {"author_surnames": (), "year": None})
        )
        if not match_query(sent_query.title or ""):
            return self._unsupported(sent_query, "the title has no searchable words")
        request = self.search_request(sent_query)
        sent = self.send_or_unavailable(sent_query, request)
        if isinstance(sent, ProviderCall):
            return sent
        return self._map_single(sent_query, request, sent, search=True)

    def lookup_batch(self, identifiers: tuple[Identifier, ...]) -> tuple[ProviderCall, ...]:
        """Supported ids: sorted by their S2 form, de-duplicated, chunked by :data:`MAX_BATCH`
        into ``POST /paper/batch``; a ``null`` answer is looked up singly. A chunk of one id
        is a singleton lookup. Output order == input order."""
        batchable = sorted(
            {(paper_id(i), i.type.value, i.value): i for i in identifiers if i.type in _PREFIX}.items()
        )
        ordered = [i for _, i in batchable]
        calls: dict[tuple[IdentifierType, str], ProviderCall] = {}
        for start in range(0, len(ordered), MAX_BATCH):
            chunk = ordered[start : start + MAX_BATCH]
            if len(chunk) == 1:
                continue
            calls.update(self._lookup_chunk(tuple(chunk)))
        out: list[ProviderCall] = []
        for identifier in identifiers:
            key = (identifier.type, identifier.value)
            if key not in calls:
                calls[key] = self.lookup_by_id(identifier)
            out.append(calls[key])
        return tuple(out)

    def _lookup_chunk(self, chunk: tuple[Identifier, ...]) -> dict[tuple[IdentifierType, str], ProviderCall]:
        queries = tuple(self._lookup_query(i) for i in chunk)
        request = self.batch_request(queries)
        out: dict[tuple[IdentifierType, str], ProviderCall] = {}
        answer = self.send_or_unavailable(queries[0], request)
        if isinstance(answer, ProviderCall):
            for q, i in zip(queries, chunk, strict=True):
                out[(i.type, i.value)] = ProviderCall(
                    result=answer.result.model_copy(update={"query": q}), evidence=answer.evidence
                )
            return out
        reason, papers = self._batch_body(answer, len(chunk))
        if reason is not None or papers is None:
            ev = self._evidence(
                request,
                answer,
                Outcome.UNAVAILABLE,
                unavailable_reason=reason or UnavailableReason.UNEXPECTED_RESPONSE,
            )
            for q, i in zip(queries, chunk, strict=True):
                out[(i.type, i.value)] = self._call(
                    q, Outcome.UNAVAILABLE, (ev,), reason=ev.unavailable_reason
                )
            return out
        for q, i, paper in zip(queries, chunk, papers, strict=True):
            if paper is None:
                continue  # a null is never NOT_FOUND: the caller looks the id up singly
            if _contradicts(i, paper):
                ev = self._evidence(
                    request,
                    answer,
                    Outcome.UNAVAILABLE,
                    unavailable_reason=UnavailableReason.UNEXPECTED_RESPONSE,
                    json_paths_used=tuple(sorted(paper.paths)),
                    query_interpretation=paper_id(i),
                )
                out[(i.type, i.value)] = self._call(
                    q, Outcome.UNAVAILABLE, (ev,), reason=UnavailableReason.UNEXPECTED_RESPONSE
                )
                continue
            ev = self._evidence(
                request,
                answer,
                Outcome.FOUND,
                json_paths_used=tuple(sorted(paper.paths)),
                query_interpretation=paper_id(i),
            )
            out[(i.type, i.value)] = self._call(
                q, Outcome.FOUND, (ev,), records=(paper.record(self.name, ev.evidence_id),)
            )
        return out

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
            response_media_type=_media_type(response) or None,
            response_size=len(response.body),
            retrieved_at=response.retrieved_at,
            attempts=response.attempts,
            elapsed_ms=response.elapsed_ms,
            from_cache=response.from_cache,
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

    @staticmethod
    def _prefilter(response: HttpResponse) -> UnavailableReason | None:
        """Status mapping plus the HTML-on-2xx rule; None means the body must be read."""
        outcome, reason = default_http_outcome(response)
        if outcome is not None:
            return reason
        media = _media_type(response)
        if 200 <= response.status < 300 and media in ("text/html", "application/xhtml+xml"):
            return UnavailableReason.ANTI_BOT
        return None

    def _map_single(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, *, search: bool
    ) -> ProviderCall:
        reason = self._prefilter(response)
        rule: str | None = None
        papers: list[_Paper] = []
        paths: tuple[str, ...] = ()
        if reason is None:
            if response.status == 404:
                message = _error_message(response)
                if search and message == _MATCH_404:
                    rule = SEARCH_NOT_FOUND_RULE
                elif not search and message is not None and _LOOKUP_404_RE.fullmatch(message):
                    rule = LOOKUP_NOT_FOUND_RULE
                else:
                    reason = UnavailableReason.UNEXPECTED_RESPONSE
            elif response.status != 200 or _media_type(response) != "application/json":
                reason = UnavailableReason.UNEXPECTED_RESPONSE
            else:
                try:
                    papers, paths = self._single_body(response, search=search)
                except _Drift:
                    reason = UnavailableReason.UNEXPECTED_RESPONSE
                else:
                    if not papers:
                        reason = UnavailableReason.UNEXPECTED_RESPONSE  # 200 match without data
                    elif query.identifier is not None and _contradicts(query.identifier, papers[0]):
                        reason = UnavailableReason.UNEXPECTED_RESPONSE  # a record of another id
                        papers = []
        if reason is not None:
            outcome = Outcome.UNAVAILABLE
        elif rule is not None:
            outcome = Outcome.NOT_FOUND
            paths = ("$.error",)
        else:
            outcome = Outcome.FOUND
        ev = self._evidence(
            request,
            response,
            outcome,
            unavailable_reason=reason,
            not_found_rule=rule,
            json_paths_used=paths,
        )
        generalize = ("$.data[0]", "$.data[*]") if search else None
        records = tuple(p.record(self.name, ev.evidence_id, generalize) for p in papers)
        return self._call(query, outcome, (ev,), reason=reason, records=records)

    @staticmethod
    def _single_body(response: HttpResponse, *, search: bool) -> tuple[list[_Paper], tuple[str, ...]]:
        data = _json(response)
        if not search:
            paper = _parse_paper(data, "$")
            return [paper], tuple(sorted(paper.paths))
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise _Drift("$.data is not a list")
        papers = [_parse_paper(item, f"$.data[{i}]") for i, item in enumerate(data["data"])]
        paths = {"$.data"}
        for i, p in enumerate(papers):
            prefix = f"$.data[{i}]"
            paths.update("$.data[*]" + x[len(prefix) :] for x in p.paths)
        return papers, tuple(sorted(paths))

    def _batch_body(
        self, response: HttpResponse, expected: int
    ) -> tuple[UnavailableReason | None, list[_Paper | None] | None]:
        reason = self._prefilter(response)
        if reason is not None:
            return reason, None
        if response.status != 200 or _media_type(response) != "application/json":
            return UnavailableReason.UNEXPECTED_RESPONSE, None
        try:
            data = _json(response)
            if not isinstance(data, list) or len(data) != expected:
                raise _Drift("batch answer is not an array aligned with the ids")
            papers = [None if item is None else _parse_paper(item, f"$[{i}]") for i, item in enumerate(data)]
        except _Drift:
            return UnavailableReason.UNEXPECTED_RESPONSE, None
        return None, papers
