"""DataCite REST ``/dois/{doi}`` and title search; relatedIdentifiers (IsVersionOf); arXiv 10.48550
DOIs.

Requests (docs/research/04 section 3; VERIFICATION_PROTOCOL.md sections 9.1 and 9.2):

* **Lookup** ``GET https://api.datacite.org/dois/{doi}`` for a DOI, and for an arXiv id the
  derived DataCite DOI ``10.48550/arxiv.<base id>`` (section 9.1 item 3). The request's
  :class:`~citeproof.model.provider.OutboundQuery` names the identifier the entry actually
  holds, so an arXiv lookup is audited as an ``arxiv`` identifier: when the user removes
  ``arxiv`` from ``privacy.allowed_identifier_types`` the privacy guard refuses it (ADR-019).
* **Search** ``GET https://api.datacite.org/dois?query=titles.title:"<title>"&page[size]=<n>``.
  Only the title is sent. ``search(..., arxiv_only=True)`` adds ``client-id=arxiv.content``
  (the preprint search of section 9.2).
* The contact email (DataCite's "identified" rate-limit tier) is a ``mailto`` credential
  slot, declared only when the user configured an email (``ProviderContext.has_contact_email``).

Tri-state mapping:

* 200 JSON:API document with a ``data`` object whose DOI is the requested one: FOUND.
* 404 JSON with an ``errors`` list carrying status ``404``: NOT_FOUND under
  ``datacite.404_json@1`` (VERIFICATION_PROTOCOL.md section 6). A 404 with any other body
  (an HTML error page) is ``UNAVAILABLE(unexpected_response)``.
* Search answer 200 with ``data: []`` and ``meta.total = 0``: NOT_FOUND under
  ``datacite.search_empty@1``. That only says *this search* returned nothing; the verdict
  policy decides what it means (``search.no_candidate``), never this provider.
* 202, 3xx, 401, 403, 429, 5xx: :func:`~citeproof.providers.base.default_http_outcome`.
  An HTML page instead of JSON is ``UNAVAILABLE(anti_bot)`` when it carries a bot-challenge
  marker and ``UNAVAILABLE(unexpected_response)`` otherwise; so is any schema drift.

Mapping (``normalize.provider_kind@1`` for the work kind, VERIFICATION_PROTOCOL.md 8.7):
main title = the first ``titles[]`` entry without ``titleType``, subtitle = the first
``Subtitle``; creators from ``familyName``/``givenName`` (``name`` split at the first comma;
``Organizational`` names kept whole) with ORCIDs from ``nameIdentifiers``; issued from
``publicationYear`` (month and day from an ``Issued`` date of the same year); container,
volume, issue and pages from ``container``; publisher as string or ``{"name": ...}``.
Version relations (``IsVersionOf``, ``HasVersion``, ``IsPreviousVersionOf``,
``IsNewVersionOf``, ``IsIdenticalTo``, ``IsPreprintOf``, ``HasPreprint``) with a DOI or arXiv
target become sorted :class:`~citeproof.model.provider.Relation` records. Every record cites
its evidence with the JSON paths it was read from. On a preprint record (arXiv registers the
journal DOI an author supplies as ``IsVersionOf``) ``IsVersionOf`` and ``IsPreprintOf`` point
to the published version (``preprint_of``); on any other record ``IsVersionOf`` names another
version only (a Zenodo version names its concept DOI with it).

:meth:`DataCiteProvider.lookup_related` is the relation follow-up lookup of
VERIFICATION_PROTOCOL.md section 9.3: the ``/dois/{doi}`` request, with the query recorded in
``RetrievalMode.RELATION``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Final
from urllib.parse import quote

from citeproof.core.normalize.identifiers import (
    arxiv_doi,
    arxiv_from_doi,
    clean_doi,
    normalize_arxiv,
)
from citeproof.core.normalize.names import person_from_parts
from citeproof.core.normalize.text import clean, scrub_surrogates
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
from citeproof.model.provider import (
    LookupResult,
    OutboundQuery,
    ProviderRecord,
    Relation,
    relation_sort_key,
)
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
    "ARXIV_CLIENT_ID",
    "NOT_FOUND_RULE",
    "SEARCH_EMPTY_RULE",
    "VERSION_RELATION_TYPES",
    "DataCiteProvider",
    "map_record",
    "work_kind",
]

API_BASE: Final = "https://api.datacite.org"
#: DataCite repository (client) id of arXiv, for the preprint search filter.
ARXIV_CLIENT_ID: Final = "arxiv.content"
NOT_FOUND_RULE: Final = "datacite.404_json@1"
SEARCH_EMPTY_RULE: Final = "datacite.search_empty@1"
#: DataCite relation types that link versions of one work (VERIFICATION_PROTOCOL.md 1.3).
VERSION_RELATION_TYPES: Final[tuple[str, ...]] = (
    "HasPreprint",
    "HasVersion",
    "IsIdenticalTo",
    "IsNewVersionOf",
    "IsPreprintOf",
    "IsPreviousVersionOf",
    "IsVersionOf",
)
DEFAULT_SEARCH_ROWS: Final = 10

_ACCEPT: Final = (("accept", "application/json"),)
_MAILTO: Final = Credential(slot="contact_email", placement="query", name="mailto")
#: Characters kept verbatim in a DOI path segment (all valid in an RFC 3986 path).
_PATH_SAFE: Final = "/:;()"
_ORCID_RE: Final = re.compile(r"([0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X])$")
_ANTI_BOT_MARKERS: Final[tuple[bytes, ...]] = (
    b"anubis",
    b"making sure you're not a bot",
    b"making sure you&#39;re not a bot",
    b"cf-chl",
    b"challenge-platform",
    b"just a moment...",
)
_KIND_BY_GENERAL: Final[Mapping[str, WorkKind]] = {
    "Preprint": WorkKind.PREPRINT,
    "JournalArticle": WorkKind.JOURNAL_ARTICLE,
    "ConferencePaper": WorkKind.PROCEEDINGS_ARTICLE,
    "Book": WorkKind.BOOK,
    "BookChapter": WorkKind.BOOK_CHAPTER,
    "Dissertation": WorkKind.THESIS,
    "Report": WorkKind.REPORT,
    "Dataset": WorkKind.DATASET,
    "Software": WorkKind.SOFTWARE,
    "ComputationalNotebook": WorkKind.SOFTWARE,
    "Standard": WorkKind.STANDARD,
}


class _Drift(ValueError):
    """The body does not have the documented shape (schema drift)."""


# ----------------------------------------------------------------------------- helpers
def _media_type(response: HttpResponse) -> str | None:
    value = response.header("content-type")
    return value.split(";")[0].strip().lower() if value else None


def _is_html(response: HttpResponse) -> bool:
    media = _media_type(response) or ""
    head = response.body[:512].lstrip().lower()
    return "html" in media or head.startswith((b"<!doctype html", b"<html"))


def _non_json_reason(response: HttpResponse) -> UnavailableReason:
    """An HTML page where JSON was expected: a bot challenge or some other error page."""
    head = response.body[:65536].lower()
    if _is_html(response) and any(m in head for m in _ANTI_BOT_MARKERS):
        return UnavailableReason.ANTI_BOT
    return UnavailableReason.UNEXPECTED_RESPONSE


def _parse_json(response: HttpResponse) -> Any:
    if _is_html(response):
        raise _Drift("html")
    try:
        return json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _Drift("json") from None


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    out = clean(scrub_surrogates(value))
    return out or None


def _obj(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _Drift(f"{where} is not an object")
    return value


def _list(value: Any, where: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise _Drift(f"{where} is not a list")
    return value


def _year(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 9999 else None
    if isinstance(value, str) and value.strip().isdigit():
        year = int(value.strip())
        return year if 1 <= year <= 9999 else None
    return None


def _date_parts(value: Any) -> DateParts | None:
    """``YYYY``, ``YYYY-MM`` or ``YYYY-MM-DD`` prefix of an ISO date string."""
    if not isinstance(value, str):
        return None
    m = re.match(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?", value.strip())
    if m is None:
        return None
    year = int(m.group(1))
    month = int(m.group(2)) if m.group(2) else None
    day = int(m.group(3)) if m.group(3) else None
    if year < 1 or (month is not None and not 1 <= month <= 12):
        return None
    if day is not None and not 1 <= day <= 31:
        day = None
    return DateParts(year=year, month=month, day=day)


# ----------------------------------------------------------------------------- mapping
def work_kind(resource_type_general: str | None, doi: str | None, has_arxiv_identifier: bool) -> WorkKind:
    """VERIFICATION_PROTOCOL.md 8.7, DataCite row. Older arXiv DOIs carry ``Text``."""
    if resource_type_general == "Text" and (
        (doi is not None and doi.startswith("10.48550/")) or has_arxiv_identifier
    ):
        return WorkKind.PREPRINT
    if resource_type_general is None:
        return WorkKind.OTHER
    return _KIND_BY_GENERAL.get(resource_type_general, WorkKind.OTHER)


def _orcid(name_identifiers: Sequence[Any]) -> str | None:
    for ni in name_identifiers:
        if not isinstance(ni, dict):
            continue
        scheme = str(ni.get("nameIdentifierScheme") or "").strip().upper()
        value = ni.get("nameIdentifier")
        if scheme == "ORCID" and isinstance(value, str):
            m = _ORCID_RE.search(value.strip().rstrip("/"))
            if m is not None:
                return m.group(1)
    return None


def _person(creator: dict[str, Any]) -> Person | None:
    name = _text(creator.get("name"))
    orcid = _orcid(_list(creator.get("nameIdentifiers"), "nameIdentifiers"))
    if creator.get("nameType") == "Organizational":
        return Person(raw=name, literal=name, orcid=orcid) if name else None
    return person_from_parts(
        _text(creator.get("givenName")), _text(creator.get("familyName")), name=name, orcid=orcid
    )


def _publisher(value: Any) -> str | None:
    if isinstance(value, dict):
        return _text(value.get("name"))
    return _text(value)


def _pages(first: str | None, last: str | None) -> str | None:
    if first and last and last != first:
        return f"{first}-{last}"
    return first or last


def _relation_target(rel: dict[str, Any]) -> Identifier | None:
    kind = str(rel.get("relatedIdentifierType") or "")
    value = rel.get("relatedIdentifier")
    if not isinstance(value, str):
        return None
    if kind == "DOI":
        doi = clean_doi(value)
        return None if doi is None else Identifier(type=IdentifierType.DOI, value=doi)
    if kind == "arXiv":
        parsed = normalize_arxiv(value)
        return None if parsed is None else Identifier(type=IdentifierType.ARXIV, value=parsed.base)
    return None


def map_record(data: Any, base_path: str, evidence_id: str) -> tuple[ProviderRecord, tuple[str, ...]]:
    """Map one JSON:API ``dois`` resource to a :class:`ProviderRecord`.

    Returns the record and the JSON paths read. Raises ``ValueError`` (``_Drift``) when the
    resource does not have the documented shape (no DOI, no attributes).
    """
    res = _obj(data, base_path)
    a = _obj(res.get("attributes"), f"{base_path}.attributes")
    ap = f"{base_path}.attributes"
    paths: list[str] = [f"{ap}.doi"]
    raw_doi = a.get("doi") if isinstance(a.get("doi"), str) else res.get("id")
    doi = clean_doi(raw_doi) if isinstance(raw_doi, str) else None
    if doi is None:
        raise _Drift("record without a valid DOI")

    # identifiers: the DOI, plus the arXiv id of a 10.48550 DOI or an identifiers[] arXiv entry
    arxiv_base: str | None = None
    arxiv_version: int | None = None
    from_doi = arxiv_from_doi(doi)
    if from_doi is not None:
        arxiv_base = from_doi.base
    has_arxiv_identifier = False
    for i, ident in enumerate(_list(a.get("identifiers"), "identifiers")):
        if isinstance(ident, dict) and ident.get("identifierType") == "arXiv":
            has_arxiv_identifier = True
            paths.append(f"{ap}.identifiers[{i}].identifier")
            parsed = normalize_arxiv(str(ident.get("identifier") or ""))
            if parsed is not None and arxiv_base is None:
                arxiv_base = parsed.base
    if arxiv_base is not None:
        version = a.get("version")
        if isinstance(version, str) and version.strip().isdigit() and int(version.strip()) >= 1:
            arxiv_version = int(version.strip())
            paths.append(f"{ap}.version")

    # titles: main = first without titleType, subtitle = first "Subtitle"; every other title
    # (AlternativeTitle, TranslatedTitle, Other, further untyped ones) is an alternate title
    title: str | None = None
    subtitle: str | None = None
    alternates: list[str] = []
    for i, t in enumerate(_list(a.get("titles"), "titles")):
        if not isinstance(t, dict):
            continue
        text = _text(t.get("title"))
        if text is None:
            continue
        ttype = t.get("titleType")
        paths.append(f"{ap}.titles[{i}].title")
        if ttype is None and title is None:
            title = text
        elif ttype == "Subtitle" and subtitle is None:
            subtitle = text
        elif ttype != "Subtitle" and text not in alternates:
            alternates.append(text)
    if title is None and alternates:
        title = alternates.pop(0)

    # creators
    authors: list[Person] = []
    creators = _list(a.get("creators"), "creators")
    for c in creators:
        if isinstance(c, dict):
            person = _person(c)
            if person is not None:
                authors.append(person)
    if creators:
        paths.append(f"{ap}.creators")

    # dates: issued from publicationYear (month/day from an Issued date of that year);
    # the year set holds publicationYear and every dates[] year (one per arXiv version)
    issued: DateParts | None = None
    years: set[int] = set()
    year = _year(a.get("publicationYear"))
    if year is not None:
        issued = DateParts(year=year)
        years.add(year)
        paths.append(f"{ap}.publicationYear")
    for i, d in enumerate(_list(a.get("dates"), "dates")):
        if not isinstance(d, dict):
            continue
        parts = _date_parts(d.get("date"))
        if parts is None:
            continue
        years.add(parts.year)
        paths.append(f"{ap}.dates[{i}].date")
        is_issued = d.get("dateType") == "Issued"
        if is_issued and year is not None and parts.year == year and issued == DateParts(year=year):
            issued = parts

    # container
    container_title = volume = issue = pages = None
    container = a.get("container")
    if isinstance(container, dict) and container:
        container_title = _text(container.get("title"))
        volume = _text(container.get("volume"))
        issue = _text(container.get("issue"))
        pages = _pages(_text(container.get("firstPage")), _text(container.get("lastPage")))
        paths.extend(
            f"{ap}.container.{k}"
            for k, v in (
                ("title", container_title),
                ("volume", volume),
                ("issue", issue),
                ("firstPage", pages),
            )
            if v is not None
        )

    publisher = _publisher(a.get("publisher"))
    if publisher is not None:
        paths.append(f"{ap}.publisher")

    types = a.get("types")
    raw_general = types.get("resourceTypeGeneral") if isinstance(types, dict) else None
    general = raw_general if isinstance(raw_general, str) else None
    if general is not None:
        paths.append(f"{ap}.types.resourceTypeGeneral")

    ref_paths: list[str] = []
    relations: dict[tuple[str, str, str], Relation] = {}
    for i, rel in enumerate(_list(a.get("relatedIdentifiers"), "relatedIdentifiers")):
        if not isinstance(rel, dict) or rel.get("relationType") not in VERSION_RELATION_TYPES:
            continue
        target = _relation_target(rel)
        if target is None:
            continue
        rp = f"{ap}.relatedIdentifiers[{i}]"
        ref_paths.append(rp)
        r = Relation(
            type=str(rel["relationType"]),
            target=target,
            evidence=EvidenceRef(evidence_id=evidence_id, provider="datacite", json_paths=(rp,)),
        )
        relations.setdefault(relation_sort_key(r), r)
    paths.extend(ref_paths)

    record_paths = tuple(sorted(set(paths)))
    record = ProviderRecord(
        provider="datacite",
        provider_record_id=doi,
        identifiers=IdentifierSet(doi=doi, arxiv=arxiv_base, arxiv_version=arxiv_version),
        title=title,
        subtitle=subtitle,
        authors=tuple(authors),
        issued=issued,
        year_set=tuple(sorted(years)),
        alternate_titles=tuple(alternates),
        container_title=container_title,
        volume=volume,
        issue=issue,
        pages=pages,
        publisher=publisher,
        work_kind=work_kind(general, doi, has_arxiv_identifier),
        provider_type=general,
        relations=tuple(relations[k] for k in sorted(relations)),
        evidence=EvidenceRef(evidence_id=evidence_id, provider="datacite", json_paths=record_paths),
    )
    return record, record_paths


# ----------------------------------------------------------------------------- provider
class DataCiteProvider(Provider):
    """DataCite REST API v2 (``api.datacite.org``): DOI lookup, arXiv-id lookup via 10.48550,
    title search."""

    name: ClassVar[str] = "datacite"
    adapter_version: ClassVar[str] = "datacite@1"

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            name=self.name,
            adapter_version=self.adapter_version,
            role=ProviderRole.SEARCH_REGISTRY,
            lookup_id_types=(IdentifierType.DOI, IdentifierType.ARXIV),
            supports_search=True,
            search_fields=(QueryField.TITLE,),
            search_rows=DEFAULT_SEARCH_ROWS,
            max_pages=1,
            max_batch=1,
            batch_absence_means="unknown",
            response_headers_read=("content-type",),
            key_requirement="none",
            # 500 requests / 5 min per IP unidentified (docs/research/04 section 3.1); 1/s stays below it.
            rate_limit=RateLimitPolicy(min_interval_ms=1000, max_concurrency=1),
            provides_relations=True,
            provides_retractions=False,
            data_license="CC0",
            terms_url="https://support.datacite.org/docs/api",
            attribution_required=False,
        )

    # -- requests -----------------------------------------------------------------
    def _credentials(self) -> tuple[Credential, ...]:
        return (_MAILTO,) if self.context.has_contact_email else ()

    def doi_for(self, identifier: Identifier) -> str | None:
        """The DataCite DOI looked up for ``identifier`` (an arXiv id maps to 10.48550)."""
        if identifier.type is IdentifierType.DOI:
            return identifier.value
        if identifier.type is IdentifierType.ARXIV:
            return arxiv_doi(identifier.value)
        return None

    def lookup_request(
        self, identifier: Identifier, *, mode: RetrievalMode = RetrievalMode.IDENTIFIER_LOOKUP
    ) -> HttpRequest | None:
        doi = self.doi_for(identifier)
        if doi is None:
            return None
        query = OutboundQuery(provider=self.name, mode=mode, identifier=identifier)
        return HttpRequest(
            provider=self.name,
            url=f"{API_BASE}/dois/{quote(doi, safe=_PATH_SAFE)}",
            headers=_ACCEPT,
            credentials=self._credentials(),
            timeout_s=self.context.timeout_s,
            queries=(query,),
        )

    def search_request(self, query: OutboundQuery, *, arxiv_only: bool = False) -> HttpRequest:
        if query.title is None:
            raise ValueError("a DataCite search needs a title")
        rows = self.context.search_rows or DEFAULT_SEARCH_ROWS
        phrase = query.title.replace("\\", "\\\\").replace('"', '\\"')
        params: list[tuple[str, str]] = [
            ("query", f'titles.title:"{phrase}"'),
            ("page[size]", str(rows)),
        ]
        if arxiv_only:
            params.append(("client-id", ARXIV_CLIENT_ID))
        return HttpRequest(
            provider=self.name,
            url=f"{API_BASE}/dois",
            params=tuple(params),
            headers=_ACCEPT,
            credentials=self._credentials(),
            timeout_s=self.context.timeout_s,
            queries=(query,),
        )

    # -- calls --------------------------------------------------------------------
    def lookup_by_id(
        self, identifier: Identifier, *, mode: RetrievalMode = RetrievalMode.IDENTIFIER_LOOKUP
    ) -> ProviderCall:
        request = self.lookup_request(identifier, mode=mode)
        if request is None:
            query = OutboundQuery(provider=self.name, mode=mode, identifier=identifier)
            return _no_request(self.name, query, UnavailableReason.UNSUPPORTED, identifier.type.value)
        query = request.queries[0]
        sent = self.send_or_unavailable(query, request)
        if isinstance(sent, ProviderCall):
            return sent
        expected = self.doi_for(identifier)
        assert expected is not None
        return self._map_lookup(query, request, sent, expected)

    def lookup_related(self, identifier: Identifier) -> ProviderCall:
        """Relation follow-up lookup (section 9.3): the ``/dois/{doi}`` request in relation mode."""
        return self.lookup_by_id(identifier, mode=RetrievalMode.RELATION)

    def search(self, query: OutboundQuery, *, arxiv_only: bool = False) -> ProviderCall:
        if query.provider != self.name or query.mode is not RetrievalMode.SEARCH or query.title is None:
            return _no_request(self.name, query, UnavailableReason.UNSUPPORTED, "not a title search")
        request = self.search_request(query, arxiv_only=arxiv_only)
        sent = self.send_or_unavailable(query, request)
        if isinstance(sent, ProviderCall):
            return sent
        return self._map_search(query, request, sent)

    # -- mapping ------------------------------------------------------------------
    def _evidence(
        self,
        request: HttpRequest,
        response: HttpResponse,
        outcome: Outcome,
        *,
        reason: UnavailableReason | None = None,
        rule: str | None = None,
        paths: Sequence[str] = (),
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
            unavailable_reason=reason,
            not_found_rule=rule,
            response_sha256=response.body_sha256(),
            response_media_type=_media_type(response),
            response_size=len(response.body),
            json_paths_used=tuple(sorted(set(paths))),
            retrieved_at=response.retrieved_at,
            attempts=response.attempts,
            elapsed_ms=response.elapsed_ms,
            from_cache=response.from_cache,
        )

    def _unavailable(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, reason: UnavailableReason
    ) -> ProviderCall:
        ev = self._evidence(request, response, Outcome.UNAVAILABLE, reason=reason)
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=Outcome.UNAVAILABLE,
                unavailable_reason=reason,
                evidence_ids=(ev.evidence_id,),
                message=f"HTTP {response.status}: {reason.value}",
            ),
            evidence=(ev,),
        )

    def _not_found(
        self,
        query: OutboundQuery,
        request: HttpRequest,
        response: HttpResponse,
        rule: str,
        paths: Sequence[str],
    ) -> ProviderCall:
        ev = self._evidence(request, response, Outcome.NOT_FOUND, rule=rule, paths=paths)
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=Outcome.NOT_FOUND,
                evidence_ids=(ev.evidence_id,),
                message=rule,
            ),
            evidence=(ev,),
        )

    def _found(
        self,
        query: OutboundQuery,
        request: HttpRequest,
        response: HttpResponse,
        items: Sequence[tuple[Any, str]],
    ) -> ProviderCall:
        """Map ``(resource, json_path)`` items; the evidence id is computed from the paths first."""
        # Two passes: the evidence id depends on json_paths_used, which depends on the mapping.
        provisional = "0" * 64
        mapped = [map_record(data, path, provisional) for data, path in items]
        paths = sorted({p for _, ps in mapped for p in ps} | {"$.data"})
        ev = self._evidence(request, response, Outcome.FOUND, paths=paths)
        records = tuple(map_record(data, path, ev.evidence_id)[0] for data, path in items)
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=Outcome.FOUND,
                records=records,
                evidence_ids=(ev.evidence_id,),
            ),
            evidence=(ev,),
        )

    def _map_lookup(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, expected_doi: str
    ) -> ProviderCall:
        outcome, reason = default_http_outcome(response)
        if outcome is not None:
            assert reason is not None
            return self._unavailable(query, request, response, reason)
        try:
            if response.status == 404:
                body = _obj(_parse_json(response), "$")
                errors = _list(body.get("errors"), "$.errors")
                if any(isinstance(e, dict) and str(e.get("status")) == "404" for e in errors):
                    return self._not_found(query, request, response, NOT_FOUND_RULE, ("$.errors",))
                raise _Drift("404 without a JSON:API 404 error")
            if response.status != 200:
                raise _Drift(f"status {response.status}")
            body = _obj(_parse_json(response), "$")
            data = _obj(body.get("data"), "$.data")
            record, _ = map_record(data, "$.data", "0" * 64)
            if record.identifiers.doi != expected_doi:
                raise _Drift("record DOI differs from the requested DOI")
            return self._found(query, request, response, [(data, "$.data")])
        except ValueError:
            return self._unavailable(query, request, response, _non_json_reason(response))

    def _map_search(self, query: OutboundQuery, request: HttpRequest, response: HttpResponse) -> ProviderCall:
        outcome, reason = default_http_outcome(response)
        if outcome is not None:
            assert reason is not None
            return self._unavailable(query, request, response, reason)
        try:
            if response.status != 200:
                raise _Drift(f"status {response.status}")
            body = _obj(_parse_json(response), "$")
            if "data" not in body:
                raise _Drift("no data")
            data = _list(body.get("data"), "$.data")
            meta = _obj(body.get("meta"), "$.meta")
            total = meta.get("total")
            if isinstance(total, bool) or not isinstance(total, int) or total < 0:
                raise _Drift("meta.total")
            if not data:
                if total != 0:
                    raise _Drift("empty page but meta.total > 0")
                return self._not_found(
                    query, request, response, SEARCH_EMPTY_RULE, ("$.data", "$.meta.total")
                )
            items = [(d, f"$.data[{i}]") for i, d in enumerate(data)]
            for d, p in items:
                map_record(d, p, "0" * 64)  # validate every item before building evidence
            return self._found(query, request, response, items)
        except ValueError:
            return self._unavailable(query, request, response, _non_json_reason(response))


def _no_request(provider: str, query: OutboundQuery, reason: UnavailableReason, why: str) -> ProviderCall:
    """UNAVAILABLE without evidence: nothing was sent (unsupported identifier or query)."""
    return ProviderCall(
        result=LookupResult(
            provider=provider,
            query=query,
            outcome=Outcome.UNAVAILABLE,
            unavailable_reason=reason,
            message=f"{provider} cannot answer this request ({why})",
        )
    )
