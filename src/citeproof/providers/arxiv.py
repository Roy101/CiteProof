"""arXiv export API (Atom, 1 req/3 s, single connection); version handling; existence
preferably via DataCite 10.48550.

The OAI-PMH endpoint (docs/research/04 section 2.4) is not used: VERIFICATION_PROTOCOL.md
section 9.1 routes an arXiv id to DataCite and then to the export API ``id_list`` only.

Role ``id_registry``: arXiv answers identifier lookups only and never counts towards search
coverage (VERIFICATION_PROTOCOL.md section 5). The pipeline asks DataCite for
``10.48550/arxiv.<id>`` first and comes here only when DataCite answers 404 (section 9.1
item 3).

Request: ``GET https://export.arxiv.org/api/query?id_list=<base id>``, one id per request,
without version (a bare id returns the latest version; an old-style *versioned* id gave
HTTP 500 live, docs/research/04 section 2.3b). The OutboundQuery carries the ``arxiv``
identifier, so the privacy guard refuses the request when the user removed ``arxiv`` from
``privacy.allowed_identifier_types`` (ADR-019). Pacing follows the arXiv terms of use: one
request every 3 s on a single connection; arXiv's 429 ("Rate exceeded.", plain text, no
Retry-After) lasts minutes, so retries back off from 10 s.

Parsing uses lxml with external entities, DTD loading and network access disabled
(``resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False``), on bytes.

Tri-state mapping (VERIFICATION_PROTOCOL.md section 6):

* 200 Atom feed with an ``<entry>`` whose ``<id>`` is ``…/abs/<base id>v<N>``: FOUND.
* 200 Atom feed with ``opensearch:totalResults = 0`` and no entry: NOT_FOUND under
  ``arxiv.total_results_zero@1``.
* An Atom error entry (``<id>https://arxiv.org/api/errors…</id>`` or ``<title>Error</title>``),
  whatever the status: ``UNAVAILABLE(server_error)``.
* 202, 3xx, 401, 403, 429, 5xx: :func:`~citeproof.providers.base.default_http_outcome`.
* Anything else (HTML, unparseable XML, a feed without ``totalResults``, entries that do not
  match the requested id): ``UNAVAILABLE(unexpected_response)``, or ``anti_bot`` for an HTML
  bot-challenge page.

Mapping: title (whitespace collapsed), ``author/name`` split by pybtex
(``person_from_display``), issued = ``published`` (the v1 date), the arXiv base id and the
latest version from the entry id, work kind always ``preprint``. ``<arxiv:doi>`` (the
author-supplied DOI of the published version) becomes the relation ``arxiv:doi``; it is a
version relation (VERIFICATION_PROTOCOL.md section 1.3), never the record's own DOI. When
there is no ``<arxiv:doi>``, a DOI written in ``<arxiv:journal_ref>`` (after ``doi:`` or a
resolver URL; the journal reference is otherwise free text and is not read) becomes the
relation ``arxiv:journal_ref``. Both point from the preprint to its published version
(``preprint_of``).

:meth:`ArxivProvider.lookup_related` is the relation follow-up lookup of section 9.3: the
same request, with the query recorded in ``RetrievalMode.RELATION``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import ClassVar, Final

from lxml import etree

from citeproof.core.normalize.identifiers import clean_doi, extract_dois, normalize_arxiv
from citeproof.core.normalize.names import person_from_display
from citeproof.core.normalize.text import clean, scrub_surrogates
from citeproof.model.enums import (
    EvidenceKind,
    IdentifierType,
    Outcome,
    ProviderRole,
    RetrievalMode,
    UnavailableReason,
    WorkKind,
)
from citeproof.model.evidence import Evidence, EvidenceRef
from citeproof.model.identifiers import Identifier, IdentifierSet
from citeproof.model.person import Person
from citeproof.model.provider import LookupResult, OutboundQuery, ProviderRecord, Relation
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
    "API_URL",
    "ARXIV_NS",
    "ATOM_NS",
    "DOI_RELATION",
    "JOURNAL_REF_RELATION",
    "NOT_FOUND_RULE",
    "OPENSEARCH_NS",
    "ArxivProvider",
    "safe_parser",
]

API_URL: Final = "https://export.arxiv.org/api/query"
ATOM_NS: Final = "http://www.w3.org/2005/Atom"
ARXIV_NS: Final = "http://arxiv.org/schemas/atom"
OPENSEARCH_NS: Final = "http://a9.com/-/spec/opensearch/1.1/"
NOT_FOUND_RULE: Final = "arxiv.total_results_zero@1"
#: Relation type for ``<arxiv:doi>`` (the published version's DOI), named after the element.
DOI_RELATION: Final = "arxiv:doi"
#: Relation type for a DOI written in ``<arxiv:journal_ref>`` (used only without ``<arxiv:doi>``).
JOURNAL_REF_RELATION: Final = "arxiv:journal_ref"

_A: Final = f"{{{ATOM_NS}}}"
_X: Final = f"{{{ARXIV_NS}}}"
_OS: Final = f"{{{OPENSEARCH_NS}}}"
_ACCEPT: Final = (("accept", "application/atom+xml"),)
_ERROR_ID_RE: Final = re.compile(r"^https?://arxiv\.org/api/errors")
_DATE_RE: Final = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_TOTAL: Final = "/atom:feed/opensearch:totalResults"
_ANTI_BOT_MARKERS: Final[tuple[bytes, ...]] = (
    b"anubis",
    b"making sure you're not a bot",
    b"making sure you&#39;re not a bot",
    b"cf-chl",
    b"challenge-platform",
    b"just a moment...",
)


class _Drift(ValueError):
    """The body is not the documented Atom feed (schema drift)."""


class _ErrorEntry(Exception):
    """The feed is an arXiv API error feed."""


def safe_parser() -> etree.XMLParser:
    """An XML parser that never resolves entities, loads DTDs or touches the network."""
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
        remove_blank_text=False,
    )


def _media_type(response: HttpResponse) -> str | None:
    value = response.header("content-type")
    return value.split(";")[0].strip().lower() if value else None


def _non_xml_reason(response: HttpResponse) -> UnavailableReason:
    media = _media_type(response) or ""
    head = response.body[:65536].lower()
    is_html = "html" in media or head.lstrip().startswith((b"<!doctype html", b"<html"))
    if is_html and any(m in head for m in _ANTI_BOT_MARKERS):
        return UnavailableReason.ANTI_BOT
    return UnavailableReason.UNEXPECTED_RESPONSE


def _raw_text(el: etree._Element) -> str:
    """Character data of ``el`` and its element children. Unresolved entity references
    (``&xxe;`` from a hostile DOCTYPE), comments and processing instructions contribute
    nothing; their tails do."""
    parts = [el.text or ""]
    for child in el:
        if isinstance(child.tag, str):
            parts.append(_raw_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _text(el: etree._Element | None) -> str | None:
    if el is None:
        return None
    out = clean(scrub_surrogates(_raw_text(el)))
    return out or None


def _date(value: str | None) -> DateParts | None:
    if value is None:
        return None
    m = _DATE_RE.match(value)
    if m is None:
        return None
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= year <= 9999 and 1 <= month <= 12 and 1 <= day <= 31):
        return None
    return DateParts(year=year, month=month, day=day)


def _journal_ref_doi(journal_ref: str | None) -> str | None:
    """The first DOI written in a journal reference (after ``doi:`` or a resolver URL), or
    None. A 10.48550 DOI is arXiv's own and never a published version."""
    if not journal_ref:
        return None
    for raw in extract_dois(journal_ref):
        doi = clean_doi(raw)
        if doi is not None and not doi.startswith("10.48550/"):
            return doi
    return None


def _parse_feed(response: HttpResponse) -> etree._Element:
    media = _media_type(response) or ""
    if "html" in media:
        raise _Drift("html")
    try:
        root = etree.fromstring(response.body, safe_parser())
    except (etree.XMLSyntaxError, ValueError):
        raise _Drift("xml") from None
    if root is None or root.tag != f"{_A}feed":
        raise _Drift("not an Atom feed")
    return root


def _is_error_entry(entry: etree._Element) -> bool:
    eid = _text(entry.find(f"{_A}id")) or ""
    return bool(_ERROR_ID_RE.match(eid)) or _text(entry.find(f"{_A}title")) == "Error"


def _total_results(root: etree._Element) -> int:
    text = _text(root.find(f"{_OS}totalResults"))
    if text is None or not text.isdigit():
        raise _Drift("totalResults missing")
    return int(text)


class ArxivProvider(Provider):
    """arXiv export API (Atom) lookup by arXiv id."""

    name: ClassVar[str] = "arxiv"
    adapter_version: ClassVar[str] = "arxiv@1"

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            name=self.name,
            adapter_version=self.adapter_version,
            role=ProviderRole.ID_REGISTRY,
            lookup_id_types=(IdentifierType.ARXIV,),
            supports_search=False,
            max_batch=1,
            batch_absence_means="unknown",
            response_headers_read=("content-type",),
            key_requirement="none",
            rate_limit=RateLimitPolicy(
                min_interval_ms=3000,
                max_concurrency=1,
                max_retries=2,
                backoff_base_ms=10000,
                backoff_cap_ms=60000,
            ),
            provides_relations=True,
            provides_retractions=False,
            data_license="CC0 (metadata)",
            terms_url="https://info.arxiv.org/help/api/tou.html",
            attribution_required=True,
        )

    def lookup_request(
        self, identifier: Identifier, *, mode: RetrievalMode = RetrievalMode.IDENTIFIER_LOOKUP
    ) -> HttpRequest | None:
        if identifier.type is not IdentifierType.ARXIV:
            return None
        return HttpRequest(
            provider=self.name,
            url=API_URL,
            params=(("id_list", identifier.value),),
            headers=_ACCEPT,
            timeout_s=self.context.timeout_s,
            queries=(OutboundQuery(provider=self.name, mode=mode, identifier=identifier),),
        )

    def lookup_by_id(
        self, identifier: Identifier, *, mode: RetrievalMode = RetrievalMode.IDENTIFIER_LOOKUP
    ) -> ProviderCall:
        request = self.lookup_request(identifier, mode=mode)
        if request is None:
            query = OutboundQuery(provider=self.name, mode=mode, identifier=identifier)
            return ProviderCall(
                result=LookupResult(
                    provider=self.name,
                    query=query,
                    outcome=Outcome.UNAVAILABLE,
                    unavailable_reason=UnavailableReason.UNSUPPORTED,
                    message=f"arxiv cannot look up {identifier.type.value} identifiers",
                )
            )
        query = request.queries[0]
        sent = self.send_or_unavailable(query, request)
        if isinstance(sent, ProviderCall):
            return sent
        return self._map(query, request, sent, identifier.value)

    def lookup_related(self, identifier: Identifier) -> ProviderCall:
        """Relation follow-up lookup (section 9.3): the ``id_list`` request in relation mode."""
        return self.lookup_by_id(identifier, mode=RetrievalMode.RELATION)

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

    def _call(
        self,
        query: OutboundQuery,
        evidence: Evidence,
        *,
        records: tuple[ProviderRecord, ...] = (),
        message: str | None = None,
    ) -> ProviderCall:
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=evidence.outcome,
                unavailable_reason=evidence.unavailable_reason,
                records=records,
                evidence_ids=(evidence.evidence_id,),
                message=message,
            ),
            evidence=(evidence,),
        )

    def _unavailable(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, reason: UnavailableReason
    ) -> ProviderCall:
        ev = self._evidence(request, response, Outcome.UNAVAILABLE, reason=reason)
        return self._call(query, ev, message=f"HTTP {response.status}: {reason.value}")

    def _map(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, base_id: str
    ) -> ProviderCall:
        outcome, reason = default_http_outcome(response)
        if outcome is not None:
            assert reason is not None
            return self._unavailable(query, request, response, reason)
        try:
            root = _parse_feed(response)
            entries = root.findall(f"{_A}entry")
            if any(_is_error_entry(e) for e in entries):
                raise _ErrorEntry
            if response.status != 200:
                raise _Drift(f"status {response.status}")
            total = _total_results(root)
            if total == 0:
                if entries:
                    raise _Drift("entries with totalResults 0")
                ev = self._evidence(
                    request, response, Outcome.NOT_FOUND, rule=NOT_FOUND_RULE, paths=(_TOTAL,)
                )
                return self._call(query, ev, message=NOT_FOUND_RULE)
            for index, entry in enumerate(entries, start=1):
                parsed = normalize_arxiv(_text(entry.find(f"{_A}id")) or "")
                if parsed is not None and parsed.base == base_id:
                    return self._found(query, request, response, entry, index, parsed.version)
            raise _Drift("no entry for the requested id")
        except _ErrorEntry:
            return self._unavailable(query, request, response, UnavailableReason.SERVER_ERROR)
        except ValueError:
            return self._unavailable(query, request, response, _non_xml_reason(response))

    def _found(
        self,
        query: OutboundQuery,
        request: HttpRequest,
        response: HttpResponse,
        entry: etree._Element,
        index: int,
        version: int | None,
    ) -> ProviderCall:
        base_id = query.identifier.value if query.identifier is not None else ""
        ep = f"/atom:feed/atom:entry[{index}]"
        paths: list[str] = [_TOTAL, f"{ep}/atom:id"]
        title = _text(entry.find(f"{_A}title"))
        if title is not None:
            paths.append(f"{ep}/atom:title")
        authors: list[Person] = []
        for author in entry.findall(f"{_A}author"):
            name = _text(author.find(f"{_A}name"))
            person = person_from_display(name) if name else None
            if person is not None:
                authors.append(person)
        if authors:
            paths.append(f"{ep}/atom:author/atom:name")
        issued = _date(_text(entry.find(f"{_A}published")))
        if issued is not None:
            paths.append(f"{ep}/atom:published")
        updated = _date(_text(entry.find(f"{_A}updated")))
        if updated is not None:
            paths.append(f"{ep}/atom:updated")
        years = sorted({d.year for d in (issued, updated) if d is not None})
        doi_text = _text(entry.find(f"{_X}doi"))
        published_doi = clean_doi(doi_text) if doi_text else None
        rel_type, rel_path = DOI_RELATION, f"{ep}/arxiv:doi"
        if published_doi is None:
            published_doi = _journal_ref_doi(_text(entry.find(f"{_X}journal_ref")))
            rel_type, rel_path = JOURNAL_REF_RELATION, f"{ep}/arxiv:journal_ref"
        if published_doi is not None:
            paths.append(rel_path)
        record_paths = tuple(sorted(set(paths)))
        ev = self._evidence(request, response, Outcome.FOUND, paths=record_paths)
        relations: tuple[Relation, ...] = ()
        if published_doi is not None:
            relations = (
                Relation(
                    type=rel_type,
                    target=Identifier(type=IdentifierType.DOI, value=published_doi),
                    evidence=EvidenceRef(
                        evidence_id=ev.evidence_id, provider=self.name, json_paths=(rel_path,)
                    ),
                ),
            )
        record = ProviderRecord(
            provider=self.name,
            provider_record_id=base_id,
            identifiers=IdentifierSet(arxiv=base_id, arxiv_version=version),
            title=title,
            authors=tuple(authors),
            issued=issued,
            year_set=tuple(years),
            work_kind=WorkKind.PREPRINT,
            relations=relations,
            evidence=EvidenceRef(evidence_id=ev.evidence_id, provider=self.name, json_paths=record_paths),
        )
        return self._call(query, ev, records=(record,))
