"""A minimal Crossref-like provider used ONLY to self-test the conformance suite.

It is deliberately small (``/works/{doi}`` lookups only) but follows every provider rule
of ``providers/base.py``: requests from the OutboundQuery, ``default_http_outcome``, a
documented not-found rule (``crossref.404_text_plain@1``), schema checks mapping drift to
UNAVAILABLE(unexpected_response), evidence pointing at the exchange and ``retrieved_at``
taken from the response. The real Crossref provider is ``providers/crossref.py``.

The ``Broken*`` subclasses each violate one rule, so the self-tests can show that the
suite catches it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, ClassVar

from citeproof.model import (
    DateParts,
    Evidence,
    EvidenceKind,
    EvidenceRef,
    Identifier,
    IdentifierSet,
    IdentifierType,
    LookupResult,
    OutboundQuery,
    Outcome,
    Person,
    ProviderRecord,
    ProviderRole,
    RetrievalMode,
    UnavailableReason,
)
from citeproof.providers.base import (
    Provider,
    ProviderCall,
    ProviderCapabilities,
    RaResult,
    RateLimitPolicy,
    RegistrationAgencyResolver,
    default_http_outcome,
    transport_error_call,
)
from citeproof.providers.transport import HttpRequest, HttpResponse, TransportError, exchange_for_response

NOT_FOUND_RULE = "crossref.404_text_plain@1"
_PATHS = (
    "$.message.DOI",
    "$.message.author[*].family",
    "$.message.issued.date-parts[0][0]",
    "$.message.title[0]",
)


class MiniCrossref(Provider):
    name: ClassVar[str] = "crossref"
    adapter_version: ClassVar[str] = "selftest-1"

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            name=self.name,
            adapter_version=self.adapter_version,
            role=ProviderRole.ID_REGISTRY,
            lookup_id_types=(IdentifierType.DOI,),
            response_headers_read=("content-type",),
            rate_limit=RateLimitPolicy(min_interval_ms=1000),
            data_license="facts-not-copyrightable",
            terms_url="https://www.crossref.org/documentation/retrieve-metadata/rest-api/",
        )

    def build_request(self, query: OutboundQuery) -> HttpRequest:
        assert query.identifier is not None
        return HttpRequest(
            provider=self.name,
            url=f"https://api.crossref.org/works/{query.identifier.value}",
            headers=(("accept", "application/json"),),
            queries=(query,),
        )

    def lookup_by_id(self, identifier: Identifier) -> ProviderCall:
        query = OutboundQuery(provider=self.name, mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=identifier)
        if identifier.type is not IdentifierType.DOI:
            return ProviderCall(
                result=LookupResult(
                    provider=self.name,
                    query=query,
                    outcome=Outcome.UNAVAILABLE,
                    unavailable_reason=UnavailableReason.UNSUPPORTED,
                )
            )
        request = self.build_request(query)
        answer = self.send_or_unavailable(query, request)
        if isinstance(answer, ProviderCall):
            return answer
        return self.map_response(query, request, answer)

    # ------------------------------------------------------------------ mapping
    def retrieved_at(self, response: HttpResponse) -> datetime:
        return response.retrieved_at

    def evidence(self, request: HttpRequest, response: HttpResponse, **fields: Any) -> Evidence:
        ex = exchange_for_response(request, response)
        return Evidence.build(
            kind=EvidenceKind.HTTP,
            provider=self.name,
            adapter_version=self.adapter_version,
            request_fingerprint=ex.request_fingerprint,
            exchange_id=ex.exchange_id,
            method=request.method,
            sanitized_url=ex.sanitized_url,
            http_status=response.status,
            response_sha256=response.body_sha256(),
            response_media_type=response.header("content-type"),
            response_size=len(response.body),
            retrieved_at=self.retrieved_at(response),
            **fields,
        )

    def unavailable(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, reason: UnavailableReason
    ) -> ProviderCall:
        ev = self.evidence(request, response, outcome=Outcome.UNAVAILABLE, unavailable_reason=reason)
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=Outcome.UNAVAILABLE,
                unavailable_reason=reason,
                evidence_ids=(ev.evidence_id,),
            ),
            evidence=(ev,),
        )

    def status_reason(self, response: HttpResponse) -> UnavailableReason | None:
        return default_http_outcome(response)[1]

    def map_response(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse
    ) -> ProviderCall:
        reason = self.status_reason(response)
        if reason is not None:
            return self.unavailable(query, request, response, reason)
        ctype = (response.header("content-type") or "").split(";")[0].strip()
        if (
            response.status == 404
            and ctype == "text/plain"
            and response.body.strip() == b"Resource not found."
        ):
            ev = self.evidence(request, response, outcome=Outcome.NOT_FOUND, not_found_rule=NOT_FOUND_RULE)
            return ProviderCall(
                result=LookupResult(
                    provider=self.name, query=query, outcome=Outcome.NOT_FOUND, evidence_ids=(ev.evidence_id,)
                ),
                evidence=(ev,),
            )
        if response.status != 200 or ctype != "application/json":
            return self.unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
        try:
            message = json.loads(response.body)["message"]
            doi = str(message["DOI"]).lower()
            title = str(message["title"][0])
            authors = tuple(
                Person(
                    raw=f"{a['family']}, {a.get('given', '')}".strip(", "),
                    family=a["family"],
                    given=a.get("given"),
                )
                for a in message.get("author", [])
            )
            year = int(message["issued"]["date-parts"][0][0])
        except (ValueError, KeyError, IndexError, TypeError):
            return self.unavailable(query, request, response, UnavailableReason.UNEXPECTED_RESPONSE)
        ev = self.evidence(request, response, outcome=Outcome.FOUND, json_paths_used=self.json_paths())
        record = ProviderRecord(
            provider=self.name,
            provider_record_id=doi,
            identifiers=IdentifierSet(doi=doi),
            title=title,
            authors=authors,
            issued=DateParts(year=year),
            evidence=EvidenceRef(
                evidence_id=ev.evidence_id, provider=self.name, json_paths=self.json_paths()
            ),
        )
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=Outcome.FOUND,
                records=(record,),
                evidence_ids=(ev.evidence_id,),
            ),
            evidence=(ev,),
        )

    def json_paths(self) -> tuple[str, ...]:
        return _PATHS


class BrokenClockReader(MiniCrossref):
    """Reads the wall clock for ``retrieved_at`` (forbidden)."""

    def retrieved_at(self, response: HttpResponse) -> datetime:
        return datetime.now(UTC)


class BrokenRequestShape(MiniCrossref):
    """Adds a parameter the fixtures did not record (request-shape regression)."""

    def build_request(self, query: OutboundQuery) -> HttpRequest:
        base = super().build_request(query)
        return base.model_copy(update={"params": (("rows", "5"),)})


class BrokenAntiBotReason(MiniCrossref):
    """Maps a 202 anti-bot page to unexpected_response instead of anti_bot."""

    def status_reason(self, response: HttpResponse) -> UnavailableReason | None:
        if response.status == 202:
            return UnavailableReason.UNEXPECTED_RESPONSE
        return super().status_reason(response)


class BrokenNoJsonPaths(MiniCrossref):
    """FOUND evidence without the paths it read."""

    def json_paths(self) -> tuple[str, ...]:
        return ()


class BrokenNondeterministic(MiniCrossref):
    """Output depends on how often the class was used (state leaking between runs)."""

    counter: ClassVar[int] = 0

    def map_response(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse
    ) -> ProviderCall:
        BrokenNondeterministic.counter += 1
        call = super().map_response(query, request, response)
        result = call.result.model_copy(update={"message": f"call {BrokenNondeterministic.counter}"})
        return ProviderCall(result=result, evidence=call.evidence)


class BrokenNotFoundOnErrorPage(MiniCrossref):
    """Treats every 404 as a documented not-found, even an HTML error page."""

    def map_response(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse
    ) -> ProviderCall:
        if response.status == 404:
            ev = self.evidence(
                request, response, outcome=Outcome.NOT_FOUND, not_found_rule="crossref.any_404@1"
            )
            return ProviderCall(
                result=LookupResult(
                    provider=self.name, query=query, outcome=Outcome.NOT_FOUND, evidence_ids=(ev.evidence_id,)
                ),
                evidence=(ev,),
            )
        return super().map_response(query, request, response)


class MiniRa(RegistrationAgencyResolver):
    """A minimal doi.org/ra resolver (one comma-separated batch) for the suite's RA path."""

    adapter_version: ClassVar[str] = "selftest-1"

    def resolve(self, dois: tuple[str, ...]) -> tuple[tuple[RaResult, ...], tuple[Evidence, ...]]:
        queries = tuple(
            OutboundQuery(
                provider=self.name,
                mode=RetrievalMode.IDENTIFIER_LOOKUP,
                identifier=Identifier(type=IdentifierType.DOI, value=d),
            )
            for d in dois
        )
        request = HttpRequest(
            provider=self.name,
            url="https://doi.org/ra/" + ",".join(dois),
            headers=(("accept", "application/json"),),
            queries=queries,
        )
        try:
            response = self.transport.send(request)
        except TransportError as err:
            call = transport_error_call(self.name, self.adapter_version, queries[0], request, err)
            return self._all_unavailable(dois, err.reason, call.evidence[0]), call.evidence
        ex = exchange_for_response(request, response)

        def evidence(**fields: Any) -> Evidence:
            return Evidence.build(
                kind=EvidenceKind.HTTP,
                provider=self.name,
                adapter_version=self.adapter_version,
                request_fingerprint=ex.request_fingerprint,
                exchange_id=ex.exchange_id,
                method=request.method,
                sanitized_url=ex.sanitized_url,
                http_status=response.status,
                response_sha256=response.body_sha256(),
                retrieved_at=response.retrieved_at,
                **fields,
            )

        reason = default_http_outcome(response)[1]
        if reason is None and response.status != 200:
            reason = UnavailableReason.UNEXPECTED_RESPONSE
        rows: list[Any] = []
        if reason is None:
            try:
                rows = json.loads(response.body)
                by_doi = {str(r["DOI"]).lower(): r for r in rows}
                if sorted(by_doi) != sorted(dois):
                    raise ValueError("answer does not list exactly the requested DOIs")
            except (ValueError, KeyError, TypeError):
                reason = UnavailableReason.UNEXPECTED_RESPONSE
        if reason is not None:
            ev = evidence(outcome=Outcome.UNAVAILABLE, unavailable_reason=reason)
            return self._all_unavailable(dois, reason, ev), (ev,)
        results: list[RaResult] = []
        evs: list[Evidence] = []
        for d in dois:
            row = by_doi[d]
            if row.get("status") == "DOI does not exist":
                ev = evidence(outcome=Outcome.NOT_FOUND, not_found_rule="doi_ra.does_not_exist@1")
                results.append(RaResult(doi=d, outcome=Outcome.NOT_FOUND, evidence_id=ev.evidence_id))
            else:
                ev = evidence(outcome=Outcome.FOUND, json_paths_used=("$[*].RA",))
                results.append(
                    RaResult(doi=d, outcome=Outcome.FOUND, agency=row["RA"], evidence_id=ev.evidence_id)
                )
            if ev not in evs:
                evs.append(ev)
        return tuple(results), tuple(evs)

    def _all_unavailable(
        self, dois: tuple[str, ...], reason: UnavailableReason, ev: Evidence
    ) -> tuple[RaResult, ...]:
        return tuple(
            RaResult(
                doi=d, outcome=Outcome.UNAVAILABLE, unavailable_reason=reason, evidence_id=ev.evidence_id
            )
            for d in dois
        )
