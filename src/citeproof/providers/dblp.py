"""DBLP provider: ``/rec/{key}.xml`` lookups and ``/search/publ/api`` title searches.

Behaviour (docs/research/04 section 1, VERIFICATION_PROTOCOL.md sections 6, 8.7 and 9):

* **Mandatory ``app=``.** Every request carries ``app=<ProviderContext.app_name>_<major.minor>``
  (``app=CiteProof_0.1``). Without it DBLP answers every request with HTTP 202 and an Anubis
  "Making sure you're not a bot!" page. That page, whatever its status (202, or the 200/429
  variants reported by other projects), is ``UNAVAILABLE(anti_bot)`` and is never parsed.
* **Lookup** ``GET /rec/{key}.xml`` (US-ASCII XML, parsed by lxml with entity resolution and
  network access disabled). HTTP 404 with DBLP's own error page is the documented not-found
  answer ``dblp.404_key@1``.
* **Search** ``GET /search/publ/api?q=<title tokens> <first surname>&format=json&h=<n>&c=0``.
  Only the title and the first surname are sent; punctuation is replaced by spaces because
  it splits tokens anyway and ``|``/``-``/``$`` are query operators. ``@total == "0"``
  without a ``hit`` key is ``NOT_FOUND`` under ``dblp.search_no_hits@1``: "this search found
  nothing", which the verdict policy never counts outside computer science.

JSON quirks handled (all observed live): every number is a string; a single author, hit or
``ee`` is an object instead of a list; titles carry a trailing period that DBLP adds (one
``.`` is removed, ``?``/``!`` are kept) and HTML entities (``&apos;``); arXiv DOIs are
upper-cased; author names carry a four-digit homonym suffix (``Wei Wang 0001``) that is
stripped into ``Person.dblp_homonym_suffix``. A year or volume that does not parse is
treated as missing (VERIFICATION_PROTOCOL.md A9), never as a difference.

DBLP is a computer-science registry: it is a search registry whose matches are used, but
it is not relevant for any work kind in ``data/verification/provider_relevance.yaml``, so
its silence never counts towards fabrication coverage.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final

from lxml import etree

from citeproof.core.normalize.identifiers import (
    arxiv_from_corr,
    arxiv_from_doi,
    clean_doi,
    normalize_arxiv,
    normalize_dblp,
    normalize_isbn,
)
from citeproof.core.normalize.names import person_from_dblp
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
from citeproof.providers.transport import HttpRequest, HttpResponse, exchange_for_response

__all__ = [
    "BASE_URL",
    "NOT_FOUND_KEY",
    "SEARCH_NO_HITS",
    "DblpProvider",
    "app_value",
    "dblp_search_q",
    "dblp_title",
    "dblp_work_kind",
    "is_anti_bot_page",
]

BASE_URL: Final = "https://dblp.org"
#: Documented not-found rule of a record-key lookup (VERIFICATION_PROTOCOL.md section 6).
NOT_FOUND_KEY: Final = "dblp.404_key@1"
#: A publication search that matched nothing (``hits.@total == "0"``, no ``hit``).
SEARCH_NO_HITS: Final = "dblp.search_no_hits@1"

_VERSION_RE: Final = re.compile(r"^([0-9]+)\.([0-9]+)")
_APP_UNSAFE_RE: Final = re.compile(r"[^A-Za-z0-9_.\-]")
_NON_WORD_RE: Final = re.compile(r"[^\w]+")
_INT_RE: Final = re.compile(r"^[0-9]{1,4}$")
_ORCID_RE: Final = re.compile(r"^[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]$")
_ARXIV_URL_RE: Final = re.compile(r"^https?://(?:www\.)?arxiv\.org/abs/(.+)$", re.IGNORECASE)
_ANTI_BOT_MARKERS: Final = (b"anubis", b"making sure you&#39;re not a bot", b"making sure you're not a bot")
# The title of DBLP's own error page for an unknown record key (recorded fixture not_found).
# Any other 404 (a front-end or proxy error page that merely names dblp.org) is not absence.
_DBLP_ERROR_404: Final = re.compile(rb"<title>\s*dblp:\s*error\s+404\s*</title>", re.IGNORECASE)

#: XML record element -> the search API ``type`` string of the same record.
_ELEMENT_TYPES: Final[dict[str, str]] = {
    "article": "Journal Articles",
    "inproceedings": "Conference and Workshop Papers",
    "incollection": "Parts in Books or Collections",
    "proceedings": "Editorship",
    "book": "Books and Theses",
    "phdthesis": "Books and Theses",
    "mastersthesis": "Books and Theses",
    "data": "Data and Artifacts",
}
_INFORMAL: Final = "Informal and Other Publications"


def app_value(app_name: str, tool_version: str) -> str:
    """The ``app=`` value: ``<app_name>_<major.minor>`` (``CiteProof_0.1``)."""
    match = _VERSION_RE.match(tool_version)
    version = f"{match.group(1)}.{match.group(2)}" if match else _APP_UNSAFE_RE.sub("", tool_version)
    return f"{app_name}_{version}" if version else app_name


def _tokens(text: str) -> str:
    return " ".join(_NON_WORD_RE.sub(" ", text).split())


def dblp_search_q(title: str, surname: str | None) -> str:
    """The ``q`` value: title tokens, then the first surname (punctuation becomes spaces)."""
    parts = [_tokens(title)]
    if surname:
        parts.append(_tokens(surname))
    return " ".join(p for p in parts if p)


def dblp_title(raw: str) -> str | None:
    """A DBLP title as a plain value: HTML entities decoded, whitespace collapsed and the one
    trailing period DBLP appends removed (``?`` and ``!`` are kept, ``...`` is kept)."""
    text = " ".join(html.unescape(raw).split())
    if text.endswith(".") and not text.endswith(".."):
        text = text[:-1].rstrip()
    return text or None


def dblp_work_kind(dblp_type: str | None, venue: str | None, key: str) -> WorkKind:
    """``normalize.provider_kind@1`` for DBLP (VERIFICATION_PROTOCOL.md section 8.7)."""
    corr = (venue or "").strip().casefold() == "corr"
    if dblp_type == "Journal Articles":
        return WorkKind.PREPRINT if corr else WorkKind.JOURNAL_ARTICLE
    if dblp_type == "Conference and Workshop Papers":
        return WorkKind.PROCEEDINGS_ARTICLE
    if dblp_type == _INFORMAL:
        return WorkKind.PREPRINT if corr else WorkKind.OTHER
    if dblp_type == "Parts in Books or Collections":
        return WorkKind.BOOK_CHAPTER
    if dblp_type == "Editorship":
        return WorkKind.EDITED_BOOK
    if dblp_type == "Books and Theses":
        return WorkKind.THESIS if key.startswith("phd/") else WorkKind.BOOK
    if dblp_type == "Data and Artifacts":
        return WorkKind.DATASET
    return WorkKind.OTHER


def is_anti_bot_page(response: HttpResponse) -> bool:
    """An Anubis challenge page (HTML, mentions Anubis or "Making sure you're not a bot")."""
    ctype = (response.header("content-type") or "").split(";")[0].strip().lower()
    if ctype not in ("text/html", "application/xhtml+xml", ""):
        return False
    body = response.body[:65536].lower()
    return any(marker in body for marker in _ANTI_BOT_MARKERS)


class _Drift(Exception):
    """The body does not have the documented shape (=> UNAVAILABLE(unexpected_response))."""


def _list(value: Any) -> list[Any]:
    """DBLP's "a single item is an object, several are a list" convention."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _parse_int(value: str | None) -> int | None:
    if value is None:
        return None
    text = value.strip()
    return int(text) if _INT_RE.match(text) and int(text) >= 1 else None


@dataclass
class _Fields:
    """The values of one DBLP record, from either the XML export or a search hit."""

    key: str
    dblp_type: str | None
    provider_type: str | None
    title: str | None = None
    authors: list[Person] = field(default_factory=list)
    year: int | None = None
    venues: list[str] = field(default_factory=list)
    volume: str | None = None
    number: str | None = None
    pages: str | None = None
    publisher: str | None = None
    doi: str | None = None
    ee: list[str] = field(default_factory=list)
    isbns: list[str] = field(default_factory=list)
    paths: set[str] = field(default_factory=set)


def _record(fields: _Fields, ref: EvidenceRef) -> ProviderRecord:
    venue = fields.venues[0] if fields.venues else None
    doi = fields.doi
    arxiv = None
    for link in fields.ee:
        if doi is None and clean_doi(link) is not None and "doi.org/" in link.lower():
            doi = clean_doi(link)
        match = _ARXIV_URL_RE.match(link)
        if arxiv is None and match:
            arxiv = normalize_arxiv(match.group(1))
    if arxiv is None and doi is not None:
        arxiv = arxiv_from_doi(doi)
    if arxiv is None and venue is not None and fields.volume is not None:
        arxiv = arxiv_from_corr(venue, fields.volume)
    isbns = sorted({r.isbn13 for r in (normalize_isbn(i) for i in fields.isbns) if r.isbn13 is not None})
    return ProviderRecord(
        provider=DblpProvider.name,
        provider_record_id=fields.key,
        identifiers=IdentifierSet(
            doi=doi,
            arxiv=arxiv.base if arxiv else None,
            arxiv_version=arxiv.version if arxiv else None,
            isbn=tuple(isbns),
            dblp=fields.key,
        ),
        title=fields.title,
        authors=tuple(fields.authors),
        issued=DateParts(year=fields.year) if fields.year is not None else None,
        year_set=(fields.year,) if fields.year is not None else (),
        container_title=venue,
        short_container_titles=tuple(sorted(set(fields.venues))),
        volume=fields.volume,
        issue=fields.number,
        pages=fields.pages,
        publisher=fields.publisher,
        work_kind=dblp_work_kind(fields.dblp_type, venue, fields.key),
        provider_type=fields.provider_type,
        evidence=ref,
    )


def _person(name: str, orcid: str | None) -> Person | None:
    person = person_from_dblp(name)
    if person is None:
        return None
    if orcid and _ORCID_RE.match(orcid) and person.literal is None and not person.is_others:
        person = person.model_copy(update={"orcid": orcid})
    return person


# --------------------------------------------------------------------------- XML export
_XML_PARSER: Final = etree.XMLParser(
    resolve_entities=False,
    no_network=True,
    load_dtd=False,
    dtd_validation=False,
    huge_tree=False,
    remove_comments=True,
    remove_pis=True,
)


def _text(element: Any) -> str | None:
    text = " ".join("".join(element.itertext()).split())
    return text or None


def _xml_fields(body: bytes) -> _Fields:
    """The record of a ``/rec/{key}.xml`` answer (``<dblp><article key=…>…</article></dblp>``)."""
    try:
        root = etree.fromstring(body, _XML_PARSER)
    except (etree.XMLSyntaxError, ValueError):
        raise _Drift("body is not well-formed XML") from None
    if root is None or root.tag != "dblp":
        raise _Drift("root element is not <dblp>")
    if next(root.iter(etree.Entity), None) is not None:
        # entities are never resolved (no DTD, no XXE); an unresolved one would silently
        # drop characters from a name or title
        raise _Drift("unresolved entity reference")
    children = [c for c in root if isinstance(c.tag, str)]
    if len(children) != 1:
        raise _Drift("expected exactly one record element")
    rec = children[0]
    tag = str(rec.tag)
    key = normalize_dblp(str(rec.get("key") or ""))
    if key is None:
        raise _Drift("record without a valid key")
    publtype = rec.get("publtype")
    dblp_type = _ELEMENT_TYPES.get(tag)
    if publtype == "informal" and tag in ("article", "inproceedings"):
        dblp_type = _INFORMAL
    base = f"/dblp/{tag}"
    out = _Fields(key=key, dblp_type=dblp_type, provider_type=tag if not publtype else f"{tag}/{publtype}")
    out.paths.update({f"{base}/@key"})

    def first(name: str) -> str | None:
        node = rec.find(name)
        if node is None:
            return None
        value = _text(node)
        if value is not None:
            out.paths.add(f"{base}/{name}")
        return value

    raw_title = first("title")
    out.title = dblp_title(raw_title) if raw_title else None
    for node in rec.findall("author"):
        name = _text(node)
        if name is None:
            continue
        person = _person(name, node.get("orcid"))
        if person is not None:
            out.authors.append(person)
            out.paths.add(f"{base}/author")
    out.year = _parse_int(first("year"))
    for name in ("journal", "booktitle"):
        venue = first(name)
        if venue is not None:
            out.venues.append(venue)
    out.volume = first("volume")
    out.number = first("number")
    out.pages = first("pages")
    out.publisher = first("publisher")
    for node in rec.findall("ee"):
        link = _text(node)
        if link is not None:
            out.ee.append(link)
            out.paths.add(f"{base}/ee")
    for node in rec.findall("isbn"):
        value = _text(node)
        if value is not None:
            out.isbns.append(value)
            out.paths.add(f"{base}/isbn")
    return out


# --------------------------------------------------------------------------- search JSON
def _opt_str(obj: dict[str, Any], key: str, path: str, paths: set[str]) -> str | None:
    value = obj.get(key)
    if value is None:
        return None
    if isinstance(value, list):
        value = value[0] if value else None
        if value is None:
            return None
    if not isinstance(value, str):
        raise _Drift(f"{path}.{key} is not a string")
    text = " ".join(value.split())
    if text:
        paths.add(f"{path}.{key}")
    return text or None


def _hit_fields(hit: Any, path: str) -> _Fields:
    if not isinstance(hit, dict) or not isinstance(hit.get("info"), dict):
        raise _Drift(f"{path}.info is not an object")
    info: dict[str, Any] = hit["info"]
    ipath = f"{path}.info"
    paths: set[str] = set()
    key = normalize_dblp(_opt_str(info, "key", ipath, paths) or "")
    if key is None:
        raise _Drift(f"{ipath}.key is not a DBLP key")
    dblp_type = _opt_str(info, "type", ipath, paths)
    out = _Fields(key=key, dblp_type=dblp_type, provider_type=dblp_type, paths=paths)
    raw_title = _opt_str(info, "title", ipath, paths)
    out.title = dblp_title(raw_title) if raw_title else None
    authors = info.get("authors")
    if authors is not None:
        if not isinstance(authors, dict):
            raise _Drift(f"{ipath}.authors is not an object")
        for i, item in enumerate(_list(authors.get("author"))):
            apath = f"{ipath}.authors.author[{i}]"
            if isinstance(item, str):
                name, orcid = item, None
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                name, orcid = item["text"], item.get("@orcid")
            else:
                raise _Drift(f"{apath} is not an author")
            person = _person(html.unescape(name), orcid if isinstance(orcid, str) else None)
            if person is not None:
                out.authors.append(person)
                paths.add(f"{ipath}.authors.author[*].text")
    out.year = _parse_int(_opt_str(info, "year", ipath, paths))
    for i, venue in enumerate(_list(info.get("venue"))):
        if not isinstance(venue, str):
            raise _Drift(f"{ipath}.venue[{i}] is not a string")
        if venue.strip():
            out.venues.append(" ".join(html.unescape(venue).split()))
            paths.add(f"{ipath}.venue")
    out.volume = _opt_str(info, "volume", ipath, paths)
    out.number = _opt_str(info, "number", ipath, paths)
    out.pages = _opt_str(info, "pages", ipath, paths)
    out.publisher = _opt_str(info, "publisher", ipath, paths)
    raw_doi = _opt_str(info, "doi", ipath, paths)
    out.doi = clean_doi(raw_doi) if raw_doi else None
    for i, link in enumerate(_list(info.get("ee"))):
        if not isinstance(link, str):
            raise _Drift(f"{ipath}.ee[{i}] is not a string")
        out.ee.append(link.strip())
        paths.add(f"{ipath}.ee")
    return out


@dataclass(frozen=True)
class _Hits:
    total: int
    fields: tuple[_Fields, ...]


def _search_hits(body: Any) -> _Hits:
    if not isinstance(body, dict) or not isinstance(body.get("result"), dict):
        raise _Drift("$.result is not an object")
    result: dict[str, Any] = body["result"]
    status = result.get("status")
    if isinstance(status, dict) and status.get("@code") not in (None, "200"):
        raise _Drift("$.result.status.@code is not 200")
    hits = result.get("hits")
    if not isinstance(hits, dict):
        raise _Drift("$.result.hits is not an object")
    total_raw = hits.get("@total")
    if not isinstance(total_raw, str) or not total_raw.strip().isdigit():
        raise _Drift("$.result.hits.@total is not a number string")
    total = int(total_raw.strip())
    items = _list(hits.get("hit"))
    fields = tuple(_hit_fields(h, f"$.result.hits.hit[{i}]") for i, h in enumerate(items))
    return _Hits(total=total, fields=fields)


# --------------------------------------------------------------------------- the provider
class DblpProvider(Provider):
    """DBLP (CC0). Computer-science search registry; never relevant for fabrication coverage."""

    name: ClassVar[str] = "dblp"
    adapter_version: ClassVar[str] = "1.0.0"

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            name=self.name,
            adapter_version=self.adapter_version,
            role=ProviderRole.SEARCH_REGISTRY,
            lookup_id_types=(IdentifierType.DBLP,),
            supports_search=True,
            search_fields=(QueryField.TITLE, QueryField.AUTHOR_SURNAMES),
            search_rows=10,
            max_pages=1,
            max_batch=1,
            batch_absence_means="unknown",
            response_headers_read=("content-type",),
            key_requirement="none",
            rate_limit=RateLimitPolicy(min_interval_ms=1500, max_concurrency=1),
            provides_relations=False,
            provides_retractions=False,
            data_license="CC0",
            terms_url="https://dblp.org/faq/Am+I+allowed+to+crawl+the+dblp+website.html",
        )

    @property
    def app(self) -> str:
        return app_value(self.context.app_name, self.context.tool_version)

    # ------------------------------------------------------------------ requests
    def lookup_request(self, query: OutboundQuery) -> HttpRequest:
        """``/rec/{key}.xml?app=…``."""
        if query.identifier is None or query.identifier.type is not IdentifierType.DBLP:
            raise ValueError("a DBLP lookup needs a DBLP key")
        return HttpRequest(
            provider=self.name,
            url=f"{BASE_URL}/rec/{query.identifier.value}.xml",
            params=(("app", self.app),),
            headers=(("accept", "application/xml"),),
            timeout_s=self.context.timeout_s,
            queries=(query,),
        )

    def search_request(self, query: OutboundQuery) -> HttpRequest:
        """``/search/publ/api?q=<title tokens> <first surname>&format=json&h=<n>&c=0&app=…``."""
        if query.title is None:
            raise ValueError("a search needs a title")
        rows = self.context.search_rows or self.capabilities().search_rows
        surname = query.author_surnames[0] if query.author_surnames else None
        return HttpRequest(
            provider=self.name,
            url=f"{BASE_URL}/search/publ/api",
            params=(
                ("q", dblp_search_q(query.title, surname)),
                ("format", "json"),
                ("h", str(rows)),
                ("c", "0"),
                ("app", self.app),
            ),
            headers=(("accept", "application/json"),),
            timeout_s=self.context.timeout_s,
            queries=(query,),
        )

    # ------------------------------------------------------------------ entry points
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
        query = OutboundQuery(provider=self.name, mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=identifier)
        if identifier.type is not IdentifierType.DBLP:
            return self._unsupported(query, f"dblp does not look up {identifier.type.value} identifiers")
        request = self.lookup_request(query)
        answer = self.send_or_unavailable(query, request)
        if isinstance(answer, ProviderCall):
            return answer
        return self._map_lookup(query, request, answer)

    def search(self, query: OutboundQuery) -> ProviderCall:
        if query.title is None or query.title_confidence is None:
            return self._unsupported(query, "dblp searches need a title")
        sent = OutboundQuery(
            provider=self.name,
            mode=query.mode,
            title=query.title,
            title_confidence=query.title_confidence,
            title_reasons=query.title_reasons,
            author_surnames=query.author_surnames[:1],
        )
        if not _tokens(query.title):
            return self._unsupported(sent, "the title has no searchable words")
        request = self.search_request(sent)
        answer = self.send_or_unavailable(sent, request)
        if isinstance(answer, ProviderCall):
            return answer
        return self._map_search(sent, request, answer)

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
        ev: Evidence,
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
                evidence_ids=(ev.evidence_id,),
                message=reason.value if reason is not None else None,
            ),
            evidence=(ev,),
        )

    def _unavailable(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, reason: UnavailableReason
    ) -> ProviderCall:
        ev = self._evidence(request, response, Outcome.UNAVAILABLE, unavailable_reason=reason)
        return self._call(query, Outcome.UNAVAILABLE, ev, reason=reason)

    @staticmethod
    def _status_reason(response: HttpResponse) -> UnavailableReason | None:
        """Generic mapping, plus: an Anubis page is anti-bot whatever its (non-5xx) status."""
        reason = default_http_outcome(response)[1]
        if reason is UnavailableReason.SERVER_ERROR:
            return reason
        if is_anti_bot_page(response):
            return UnavailableReason.ANTI_BOT
        return reason

    def _found(
        self,
        query: OutboundQuery,
        request: HttpRequest,
        response: HttpResponse,
        fields: tuple[_Fields, ...],
    ) -> ProviderCall:
        paths = tuple(sorted({p for f in fields for p in f.paths}))
        ev = self._evidence(request, response, Outcome.FOUND, json_paths_used=paths)
        records = tuple(
            _record(
                f,
                EvidenceRef(
                    evidence_id=ev.evidence_id, provider=self.name, json_paths=tuple(sorted(f.paths))
                ),
            )
            for f in fields
        )
        return self._call(query, Outcome.FOUND, ev, records=records)

    def _map_lookup(self, query: OutboundQuery, request: HttpRequest, response: HttpResponse) -> ProviderCall:
        reason = self._status_reason(response)
        if reason is not None:
            return self._unavailable(query, request, response, reason)
        if response.status == 404:
            if _DBLP_ERROR_404.search(response.body[:65536]) is not None:
                ev = self._evidence(request, response, Outcome.NOT_FOUND, not_found_rule=NOT_FOUND_KEY)
                return self._call(query, Outcome.NOT_FOUND, ev)
            return self._unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
        ctype = (response.header("content-type") or "").split(";")[0].strip().lower()
        if response.status != 200 or ctype not in ("application/xml", "text/xml"):
            return self._unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
        try:
            fields = _xml_fields(response.body)
        except _Drift:
            return self._unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
        return self._found(query, request, response, (fields,))

    def _map_search(self, query: OutboundQuery, request: HttpRequest, response: HttpResponse) -> ProviderCall:
        reason = self._status_reason(response)
        if reason is not None:
            return self._unavailable(query, request, response, reason)
        ctype = (response.header("content-type") or "").split(";")[0].strip().lower()
        if response.status != 200 or ctype != "application/json":
            return self._unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
        try:
            hits = _search_hits(json.loads(response.body))
        except (_Drift, ValueError, UnicodeDecodeError):
            return self._unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
        if not hits.fields:
            if hits.total != 0:
                return self._unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
            ev = self._evidence(
                request,
                response,
                Outcome.NOT_FOUND,
                not_found_rule=SEARCH_NO_HITS,
                json_paths_used=("$.result.hits.@total",),
            )
            return self._call(query, Outcome.NOT_FOUND, ev)
        return self._found(query, request, response, hits.fields)
