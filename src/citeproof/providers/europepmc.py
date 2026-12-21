"""Europe PMC REST search by DOI, PMID or PMCID: ``pubTypeList`` and ``commentCorrectionList``.

Role ``id_registry`` (``model.verdict.PROVIDER_ROLES``): Europe PMC answers identifier
lookups only and never counts towards search coverage (no title search is offered).

Request (docs/research/07 section A.4, 00 section 2)::

    GET https://www.ebi.ac.uk/europepmc/webservices/rest/search
        ?query=<id query>&resultType=core&format=json&pageSize=10[&email=<slot>]

with the identifier query

* DOI: ``DOI:"<doi>"`` (``\\`` and ``"`` escaped),
* PMID: ``EXT_ID:<pmid> AND SRC:MED``,
* PMCID: ``PMCID:<PMC id>``.

One identifier per request; the OutboundQuery carries it, so the privacy guard refuses the
request when the user removed its type from ``privacy.allowed_identifier_types`` (ADR-019).
No key exists. ``email`` (a :class:`~citeproof.providers.transport.Credential` slot) is sent
only when the user configured a contact email.

Tri-state mapping (VERIFICATION_PROTOCOL.md section 6):

* 200 JSON with ``hitCount > 0`` and at least one result carrying the requested identifier
  (DOI, or PMID of a ``MED`` record, or PMCID): FOUND, one record per such result.
* 200 JSON with ``hitCount = 0``, an empty ``resultList.result`` and ``request.queryString``
  echoing exactly the query sent: NOT_FOUND under ``europepmc.hit_count_zero@1``. (Europe PMC
  also answers ``hitCount = 0`` to a malformed query, observed live, so the echo is part of
  the rule; the query is built from a validated identifier and escaped.)
* Hits none of which carries the requested identifier, ``errCode``/``errMsg`` bodies, HTML or
  unparseable JSON: UNAVAILABLE(unexpected_response), or ``anti_bot`` for a bot-challenge page.
* 202, 3xx, 401, 403, 429, 5xx (an nginx ``503 Service Temporarily Unavailable`` HTML page was
  observed live): :func:`~citeproof.providers.base.default_http_outcome`.

Mapping (``europepmc@1``): title (NLM rules, :func:`~citeproof.providers.pubmed.nlm_title`),
``authorList.author[]`` (``lastName``/``firstName``, ``collectiveName`` literal, ORCID from
``authorId``; ``authorString`` in MEDLINE form when there is no list),
``journalInfo.dateOfPublication`` (else ``pubYear``) as issued, ``electronicPublicationDate``
and ``pubYear`` in the year set (``printPublicationDate``/``firstPublicationDate`` are not
used: Europe PMC fills unknown days with ``01``), journal title, MEDLINE/ISO abbreviations,
volume/issue/``pageInfo`` verbatim, ISSN/eISSN, ``doi``/``pmid``/``pmcid``. Work kind and
status flags come from ``pubTypeList`` (:func:`~citeproof.providers.pubmed.nlm_work_kind`);
``commentCorrectionList`` links become update notices (source ``europepmc``) and relations
exactly as PubMed ``references[]`` do. ``isOpenAccess`` is not a licence and is not read.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, ClassVar, Final

from citeproof.core.normalize.identifiers import clean_doi, normalize_issn, normalize_pmcid
from citeproof.core.normalize.names import person_from_parts
from citeproof.model.enums import (
    EvidenceKind,
    IdentifierType,
    Outcome,
    ProviderRole,
    RetrievalMode,
    UnavailableReason,
)
from citeproof.model.evidence import Evidence, EvidenceRef
from citeproof.model.identifiers import Identifier, IdentifierSet
from citeproof.model.person import Person
from citeproof.model.provider import LookupResult, OutboundQuery, ProviderRecord
from citeproof.providers.base import (
    Provider,
    ProviderCall,
    ProviderCapabilities,
    RateLimitPolicy,
    default_http_outcome,
)
from citeproof.providers.pubmed import (
    Drift,
    JsonReader,
    NlmLink,
    RecordBuilder,
    canonical_pmid,
    decode_json,
    nlm_backward_relation,
    nlm_links_to_record_parts,
    nlm_title,
    nlm_update_type,
    nlm_work_kind,
    parse_nlm_date,
    person_from_medline,
    response_reason,
    years_of,
)
from citeproof.providers.transport import Credential, HttpRequest, HttpResponse, exchange_for_response

__all__ = ["NOT_FOUND_RULE", "PAGE_SIZE", "SEARCH_URL", "EuropePmcProvider", "identifier_query"]

SEARCH_URL: Final = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
NOT_FOUND_RULE: Final = "europepmc.hit_count_zero@1"
PAGE_SIZE: Final = 10
_ORCID_RE: Final = re.compile(r"^[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]$")
_SUPPORTED: Final = (IdentifierType.DOI, IdentifierType.PMID, IdentifierType.PMCID)


def identifier_query(identifier: Identifier) -> str | None:
    """The Europe PMC query string for one identifier, or None for an unsupported type."""
    if identifier.type is IdentifierType.DOI:
        escaped = identifier.value.replace("\\", "\\\\").replace('"', '\\"')
        return f'DOI:"{escaped}"'
    if identifier.type is IdentifierType.PMID:
        return f"EXT_ID:{identifier.value} AND SRC:MED"
    if identifier.type is IdentifierType.PMCID:
        return f"PMCID:{identifier.value}"
    return None


class EuropePmcProvider(Provider):
    """Europe PMC REST search restricted to one identifier per request."""

    name: ClassVar[str] = "europepmc"
    adapter_version: ClassVar[str] = "europepmc@1"

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            name=self.name,
            adapter_version=self.adapter_version,
            role=ProviderRole.ID_REGISTRY,
            lookup_id_types=_SUPPORTED,
            supports_search=False,
            max_batch=1,
            batch_absence_means="unknown",
            response_headers_read=("content-type",),
            key_requirement="none",
            rate_limit=RateLimitPolicy(
                # Europe PMC documents no limit (docs/research/07 section A.5); one request at a time,
                # at most two per second, is a polite default.
                min_interval_ms=500,
                max_concurrency=1,
                max_retries=2,
                backoff_base_ms=2000,
                backoff_cap_ms=30000,
            ),
            provides_relations=True,
            provides_retractions=True,
            data_license="EMBL-EBI terms of use (metadata; full text only for the open-access subset)",
            terms_url="https://www.ebi.ac.uk/about/terms-of-use",
            attribution_required=True,
        )

    # -- request building ---------------------------------------------------------------
    def lookup_request(
        self, identifier: Identifier, *, mode: RetrievalMode = RetrievalMode.IDENTIFIER_LOOKUP
    ) -> HttpRequest | None:
        query = identifier_query(identifier)
        if query is None:
            return None
        credentials: tuple[Credential, ...] = ()
        if self.context.has_contact_email:
            credentials = (Credential(slot="contact_email", placement="query", name="email"),)
        return HttpRequest(
            provider=self.name,
            url=SEARCH_URL,
            params=(
                ("format", "json"),
                ("pageSize", str(PAGE_SIZE)),
                ("query", query),
                ("resultType", "core"),
            ),
            headers=(("accept", "application/json"),),
            credentials=credentials,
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
                    message=f"europepmc cannot look up {identifier.type.value} identifiers",
                )
            )
        query = request.queries[0]
        sent = self.send_or_unavailable(query, request)
        if isinstance(sent, ProviderCall):
            return sent
        return self._map(query, request, sent, identifier)

    # -- mapping --------------------------------------------------------------------------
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
        media = response.header("content-type")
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
            response_media_type=media.split(";")[0].strip().lower() if media else None,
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
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, identifier: Identifier
    ) -> ProviderCall:
        outcome, reason = default_http_outcome(response)
        if outcome is not None:
            assert reason is not None
            return self._unavailable(query, request, response, reason)
        if response.status != 200:
            return self._unavailable(query, request, response, response_reason(response))
        sent_query = dict(request.params)["query"]
        try:
            rd = JsonReader(paths=set())
            body = rd.obj(decode_json(response), "$")
            if "errCode" in body or "errMsg" in body:
                raise Drift("$.errCode: error answer")
            hit_count = body.get("hitCount")
            if isinstance(hit_count, bool) or not isinstance(hit_count, int) or hit_count < 0:
                raise Drift("$.hitCount is not a count")
            result_list = rd.obj(body.get("resultList"), "$.resultList")
            results = result_list.get("result")
            if not isinstance(results, list):
                raise Drift("$.resultList.result is not a list")
            if hit_count == 0:
                if results:
                    raise Drift("results with hitCount 0")
                echo = rd.obj(body.get("request"), "$.request").get("queryString")
                if echo != sent_query:
                    raise Drift("$.request.queryString does not echo the query sent")
                ev = self._evidence(
                    request,
                    response,
                    Outcome.NOT_FOUND,
                    rule=NOT_FOUND_RULE,
                    paths=("$.hitCount", "$.request.queryString", "$.resultList.result"),
                )
                return self._call(query, ev, message=NOT_FOUND_RULE)
            if not results:
                raise Drift("hitCount > 0 without results")
            builders: list[RecordBuilder] = []
            rd.paths.add("$.hitCount")
            for i, item in enumerate(results):
                rpath = f"$.resultList.result[{i}]"
                item_reader = JsonReader(paths=set())
                mapped = _map_result(item_reader, item_reader.obj(item, rpath), rpath)
                if mapped is not None and _carries(mapped[0], identifier):
                    builders.append(mapped[1])
                    rd.paths.update(item_reader.paths)
            if not builders:
                raise Drift("no result carries the requested identifier")
        except Drift:
            return self._unavailable(query, request, response, response_reason(response))
        paths = tuple(sorted(rd.paths))
        ev = self._evidence(request, response, Outcome.FOUND, paths=paths)
        ref = EvidenceRef(evidence_id=ev.evidence_id, provider=self.name, json_paths=paths)
        return self._call(query, ev, records=tuple(build(ref) for build in builders))


def _carries(identifiers: IdentifierSet, identifier: Identifier) -> bool:
    if identifier.type is IdentifierType.DOI:
        return identifiers.doi == identifier.value
    if identifier.type is IdentifierType.PMID:
        return identifiers.pmid == identifier.value
    return identifiers.pmcid == identifier.value


def _orcid(rd: JsonReader, author: dict[str, Any], path: str) -> str | None:
    author_id = rd.opt_obj(author, "authorId", path)
    if author_id is None or author_id.get("type") != "ORCID":
        return None
    value = rd.opt_str(author_id, "value", f"{path}.authorId")
    return value if value is not None and _ORCID_RE.match(value) else None


def _authors(rd: JsonReader, result: dict[str, Any], path: str) -> list[Person]:
    out: list[Person] = []
    author_list = rd.opt_obj(result, "authorList", path)
    if author_list is not None:
        lpath = f"{path}.authorList"
        for i, item in enumerate(rd.opt_list(author_list, "author", lpath)):
            apath = f"{lpath}.author[{i}]"
            author = rd.obj(item, apath)
            collective = rd.opt_str(author, "collectiveName", apath)
            if collective is not None:
                out.append(Person(raw=collective, literal=collective))
                continue
            person = person_from_parts(
                rd.opt_str(author, "firstName", apath),
                rd.opt_str(author, "lastName", apath),
                name=rd.opt_str(author, "fullName", apath),
                orcid=_orcid(rd, author, apath),
            )
            if person is not None:
                out.append(person)
        return out
    author_string = rd.opt_str(result, "authorString", path)
    if author_string:
        for part in author_string.rstrip(".").split(", "):
            person = person_from_medline(part)
            if person is not None:
                out.append(person)
    return out


def _map_result(
    rd: JsonReader, result: dict[str, Any], path: str
) -> tuple[IdentifierSet, RecordBuilder] | None:
    source = rd.opt_str(result, "source", path)
    record_id = rd.opt_str(result, "id", path)
    if source is None or record_id is None:
        raise Drift(f"{path}: source/id missing")
    doi_raw = rd.opt_str(result, "doi", path)
    pmid_raw = rd.opt_str(result, "pmid", path)
    pmcid_raw = rd.opt_str(result, "pmcid", path)
    identifiers_base: dict[str, Any] = {
        "doi": clean_doi(doi_raw) if doi_raw else None,
        "pmid": canonical_pmid(pmid_raw) if pmid_raw else None,
        "pmcid": normalize_pmcid(pmcid_raw) if pmcid_raw else None,
    }
    title = nlm_title(rd.opt_str(result, "title", path))
    if title is None:
        return None  # a hit without a title cannot be compared; it is not a record
    authors = _authors(rd, result, path)
    journal_info = rd.opt_obj(result, "journalInfo", path) or {}
    jpath = f"{path}.journalInfo"
    journal = rd.opt_obj(journal_info, "journal", jpath) or {}
    jjpath = f"{jpath}.journal"
    container = rd.opt_str(journal, "title", jjpath)
    shorts = {
        s
        for s in (
            rd.opt_str(journal, "medlineAbbreviation", jjpath),
            rd.opt_str(journal, "isoabbreviation", jjpath),
        )
        if s is not None and s != container
    }
    issns: set[str] = set()
    for key in ("issn", "essn"):
        raw = rd.opt_str(journal, key, jjpath)
        canonical = normalize_issn(raw).issn if raw else None
        if canonical is not None:
            issns.add(canonical)
    book = rd.opt_obj(result, "bookOrReportDetails", path) or {}
    publisher = rd.opt_str(book, "publisher", f"{path}.bookOrReportDetails")
    pub_year_raw = rd.opt_str(result, "pubYear", path)
    pub_year = parse_nlm_date(pub_year_raw)
    issued = parse_nlm_date(rd.opt_str(journal_info, "dateOfPublication", jpath)) or pub_year
    epub = parse_nlm_date(rd.opt_str(result, "electronicPublicationDate", path))
    pub_type_list = rd.opt_obj(result, "pubTypeList", path) or {}
    raw_types = pub_type_list.get("pubType")
    if isinstance(raw_types, str):
        pub_type_list = {"pubType": [raw_types]}
    pubtypes = rd.str_list(pub_type_list, "pubType", f"{path}.pubTypeList")
    kind, flags = nlm_work_kind(pubtypes)
    links: list[NlmLink] = []
    cc_list = rd.opt_obj(result, "commentCorrectionList", path) or {}
    cpath = f"{path}.commentCorrectionList"
    for i, item in enumerate(rd.opt_list(cc_list, "commentCorrection", cpath)):
        lpath = f"{cpath}.commentCorrection[{i}]"
        link = rd.obj(item, lpath)
        link_type = link.get("type")
        if not isinstance(link_type, str):
            raise Drift(f"{lpath}.type is not a string")
        if nlm_update_type(link_type) is None and not nlm_backward_relation(link_type):
            continue
        rd.paths.add(f"{lpath}.type")
        link_pmid = canonical_pmid(link.get("id")) if link.get("source") == "MED" else None
        if link_pmid is not None:
            rd.paths.update((f"{lpath}.id", f"{lpath}.source"))
        reference = link.get("reference") if isinstance(link.get("reference"), str) else None
        if reference:
            rd.paths.add(f"{lpath}.reference")
        links.append(
            NlmLink(link_type=" ".join(link_type.split()), pmid=link_pmid, reference=reference, path=lpath)
        )
    fields = {
        "volume": rd.opt_str(journal_info, "volume", jpath),
        "issue": rd.opt_str(journal_info, "issue", jpath),
        "pages": rd.opt_str(result, "pageInfo", path),
    }
    identifiers = IdentifierSet(issn=tuple(sorted(issns)), **identifiers_base)
    provider_record_id = f"{source}:{record_id}"
    year_set = years_of(issued, epub, pub_year)

    def build(ref: EvidenceRef) -> ProviderRecord:
        relations, updates = nlm_links_to_record_parts(links, EuropePmcProvider.name, ref)
        return ProviderRecord(
            provider=EuropePmcProvider.name,
            provider_record_id=provider_record_id,
            identifiers=identifiers,
            title=title,
            authors=tuple(authors),
            issued=issued,
            year_set=year_set,
            container_title=container,
            short_container_titles=tuple(sorted(shorts)),
            volume=fields["volume"],
            issue=fields["issue"],
            pages=fields["pages"],
            publisher=publisher,
            work_kind=kind,
            provider_type="; ".join(pubtypes) or None,
            relations=relations,
            updates=updates,
            flags=flags,
            evidence=ref,
        )

    return identifiers, build
