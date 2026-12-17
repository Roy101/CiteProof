"""Provider interface (port) for external bibliographic sources.

A provider is a deterministic function of (identifier | query, transport responses):
it builds :class:`~citeproof.providers.transport.HttpRequest` objects (each carrying the
:class:`~citeproof.model.provider.OutboundQuery` records it sends), sends them through the
injected :class:`~citeproof.providers.transport.Transport`, and maps responses to
normalized :class:`~citeproof.model.provider.ProviderRecord` objects plus
:class:`~citeproof.model.evidence.Evidence` that points at the recorded
:class:`~citeproof.model.snapshot.Exchange` (``exchange_for_response`` /
``exchange_for_error``). Providers never read the clock (timestamps come from the
response or the TransportError), never touch the filesystem or SQLite, never see secrets
(credentials are slots filled by the transport), and never raise for remote failures:
every call returns a tri-state :class:`ProviderCall`.

Tri-state mapping rules every provider MUST follow (see :func:`default_http_outcome`):

=====================================  =======================================
Situation                              Outcome
=====================================  =======================================
2xx with a parseable matching record   FOUND
documented "no such record" response   NOT_FOUND with ``not_found_rule`` (e.g.
                                       ``crossref.404_text_plain@1``, arXiv
                                       totalResults 0, doi.org/ra "DOI does not
                                       exist"); only HTTP 200/400/404/410
id absent from a BATCH/filter answer   NOT_FOUND only where documented
                                       (``batch_absence_means='not_found'``:
                                       doi.org/ra). Otherwise (OpenAlex filter,
                                       S2 batch null) it is NOT a non-existence
                                       fact: the id is re-tried singly or
                                       reported as UNAVAILABLE(unexpected_response)
429, provider budget exhausted         UNAVAILABLE(rate_limited|budget_exhausted)
5xx                                    UNAVAILABLE(server_error)
timeout / network error                UNAVAILABLE(timeout|network_error)
anti-bot page (DBLP 202 Anubis HTML)   UNAVAILABLE(anti_bot)  -- never parsed
3xx (redirects are followed)           UNAVAILABLE(unexpected_response)
401 / 403                              UNAVAILABLE(auth_required|blocked)
unparseable / unexpected schema        UNAVAILABLE(unexpected_response)
offline miss / replay miss / budget    UNAVAILABLE(offline|not_in_snapshot|
                                       run_budget_exhausted), RECORDED as evidence
disabled / unsupported / privacy       UNAVAILABLE(disabled|unsupported|
                                       privacy_blocked), no evidence (nothing sent)
=====================================  =======================================

Search results are never NOT_FOUND evidence of non-existence by themselves: the verdict
policy decides what "no candidate" means, and only with enough reachable providers.

Batching: identifiers are sorted, de-duplicated and chunked into ``max_batch`` slices in
that order. The cache stores per-id slices of a batch answer under a synthetic per-id
fingerprint linked to the parent exchange, so adding one DOI to a .bib does not miss the
cache for every chunk. Every batch HttpRequest lists one OutboundQuery per identifier.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar, Literal, Protocol, runtime_checkable

from pydantic import Field, model_validator

from citeproof.model.base import CPModel, Sha256Hex
from citeproof.model.enums import (
    EvidenceKind,
    IdentifierType,
    Outcome,
    ProviderRole,
    QueryField,
    RetrievalMode,
    UnavailableReason,
)
from citeproof.model.evidence import Evidence
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import LookupResult, OutboundQuery
from citeproof.model.snapshot import DatasetLookup, is_allowed_response_header
from citeproof.providers.transport import (
    HttpRequest,
    HttpResponse,
    Transport,
    TransportError,
    exchange_for_error,
)

__all__ = [
    "DatasetAnswer",
    "DatasetIndex",
    "DatasetProvider",
    "Provider",
    "ProviderCall",
    "ProviderCapabilities",
    "ProviderContext",
    "RaResult",
    "RateHeaderRule",
    "RateLimitPolicy",
    "RegistrationAgencyResolver",
    "ResponseProbe",
    "default_http_outcome",
    "relation_call",
    "transport_error_call",
]


class RateHeaderRule(CPModel):
    """How the rate-limit layer reacts to a response header (must be allow-listed, so recorded)."""

    header: str
    meaning: Literal["remaining", "limit", "interval", "reset", "concurrency", "cost"]
    action: Literal["pause_provider", "budget_exhausted", "tighten_interval", "set_concurrency"]
    threshold: int | None = Field(default=None, description="e.g. remaining <= threshold => action.")

    @model_validator(mode="after")
    def _recorded(self) -> RateHeaderRule:
        if not is_allowed_response_header(self.header) or self.header != self.header.lower():
            raise ValueError(f"header {self.header!r} must be lower-case and on the response allow-list")
        return self


class RateLimitPolicy(CPModel):
    """Per-provider pacing. Values come from research notes 02-04 and may be tightened by config.

    Examples: Crossref public = (min_interval_ms=200 single / 1000 list, max_concurrency=1);
    arXiv = (min_interval_ms=3000, max_concurrency=1); DBLP = (min_interval_ms=1500, 1).
    Every attempt (retries included) passes the provider gate. A 429 or Retry-After sets
    ``blocked_until`` for the whole provider, capped by ``max_retry_after_s``: a longer wait
    is not taken; the 429 is returned and maps to UNAVAILABLE(rate_limited).
    """

    min_interval_ms: int = Field(ge=0, description="Minimum spacing between request starts.")
    search_min_interval_ms: int | None = Field(
        default=None, ge=0, description="Separate pacing for list/search."
    )
    max_concurrency: int = Field(default=1, ge=1)
    honour_retry_after: bool = True
    max_retry_after_s: int = Field(default=60, ge=0, le=3600)
    max_retries: int = Field(default=3, ge=0, le=10)
    backoff_base_ms: int = Field(default=1000, ge=0)
    backoff_cap_ms: int = Field(default=60000, ge=0)
    header_rules: tuple[RateHeaderRule, ...] = Field(
        default=(),
        description="e.g. OpenAlex x-ratelimit-remaining-usd <= 0 => budget_exhausted; Crossref "
        "x-rate-limit-limit/interval => tighten_interval; x-concurrency-limit => set_concurrency.",
    )
    daily_request_budget: int | None = Field(default=None, ge=0)
    budget_scope: Literal["all", "list"] = Field(
        default="all",
        description="Requests a spent provider budget stops: every request, or only list requests "
        "(searches and multi-identifier lists) when single lookups are free (OpenAlex).",
    )


class ProviderCapabilities(CPModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    adapter_version: str
    role: ProviderRole
    lookup_id_types: tuple[IdentifierType, ...] = ()
    supports_search: bool = False
    search_fields: tuple[QueryField, ...] = ()
    search_rows: int = Field(default=5, ge=1, le=100, description="Default candidates per search.")
    max_pages: int = Field(default=1, ge=1, le=10)
    max_batch: int = Field(default=1, ge=1)
    batch_absence_means: Literal["not_found", "unknown"] = "unknown"
    response_headers_read: tuple[str, ...] = Field(
        default=(), description="Headers the mapping reads; each must be on the recorded allow-list."
    )
    key_requirement: Literal["none", "optional", "effectively_required", "required"] = "none"
    rate_limit: RateLimitPolicy
    provides_relations: bool = False
    provides_retractions: bool = False
    data_license: str = Field(description="e.g. 'CC0', 'facts-not-copyrightable', 'CC BY-NC (components)'.")
    terms_url: str
    attribution_required: bool = False

    @model_validator(mode="after")
    def _privacy(self) -> ProviderCapabilities:
        if self.supports_search and not self.search_fields:
            raise ValueError("search-capable providers must declare which query fields they send")
        if self.supports_search != (self.role is ProviderRole.SEARCH_REGISTRY):
            raise ValueError("exactly the search registries support search")
        bad = [h for h in self.response_headers_read if not is_allowed_response_header(h)]
        if bad:
            raise ValueError(f"headers read but not recorded (not allow-listed): {bad}")
        return self


class ProviderContext(CPModel):
    """Non-secret facts a provider may use to choose endpoints/pacing. Secrets stay in the transport."""

    has_api_key: bool = False
    has_contact_email: bool = False
    app_name: str = Field(
        default="CiteProof", pattern=r"^[A-Za-z0-9_.\-]+$", description="DBLP 'app=' value."
    )
    tool_version: str
    timeout_s: float = Field(default=20.0, gt=0, le=300)
    search_rows: int | None = Field(default=None, ge=1, le=100, description="Config override.")
    max_pages: int | None = Field(default=None, ge=1, le=10)


class ProviderCall(CPModel):
    """What a provider returns: the tri-state result and every evidence record it produced."""

    result: LookupResult
    evidence: tuple[Evidence, ...] = ()

    @model_validator(mode="after")
    def _evidence_complete(self) -> ProviderCall:
        ids = tuple(e.evidence_id for e in self.evidence)
        if ids != self.result.evidence_ids:
            raise ValueError("result.evidence_ids must list exactly the returned evidence, in order")
        return self


class RaResult(CPModel):
    """doi.org/ra answer for one DOI. NOT_FOUND means 'DOI does not exist' was stated explicitly."""

    doi: str
    outcome: Outcome
    agency: str | None = Field(default=None, description="'Crossref', 'DataCite', 'mEDRA', 'JaLC', ...")
    unavailable_reason: UnavailableReason | None = None
    evidence_id: Sha256Hex | None = None

    @model_validator(mode="after")
    def _shape(self) -> RaResult:
        if (self.outcome is Outcome.UNAVAILABLE) != (self.unavailable_reason is not None):
            raise ValueError("unavailable_reason is required iff outcome is 'unavailable'")
        if self.outcome is not Outcome.UNAVAILABLE and self.evidence_id is None:
            raise ValueError("found/not_found RA answers cite evidence")
        if (self.outcome is Outcome.FOUND) != (self.agency is not None):
            raise ValueError("agency is given iff the DOI was found")
        return self


def relation_call(call: ProviderCall) -> ProviderCall:
    """``call`` with its identifier-lookup query re-labelled ``RetrievalMode.RELATION``.

    Nothing else changes: the evidence and records are the lookup's own. A search call or a
    call already in relation mode is returned unchanged."""
    query = call.result.query
    if query.mode is not RetrievalMode.IDENTIFIER_LOOKUP:
        return call
    relabelled = OutboundQuery.model_validate({**query.model_dump(), "mode": RetrievalMode.RELATION})
    result = LookupResult.model_validate({**call.result.model_dump(), "query": relabelled})
    return ProviderCall(result=result, evidence=call.evidence)


@runtime_checkable
class ResponseProbe(Protocol):
    """Read-only view of answers already stored for this run's transport stack: the response
    cache (online and offline) or the snapshot being replayed. A probe never sends anything.

    doi.org/ra uses it to reuse the per-DOI slices of earlier batch answers (FR-042): a DOI
    whose singleton slice is stored is asked for alone (a stored answer), and only the
    remaining DOIs of its chunk go out as one batch."""

    def has_response(self, request: HttpRequest) -> bool:
        """True when ``request`` would be answered from storage without the network."""
        ...


def transport_error_call(
    provider: str, adapter_version: str, query: OutboundQuery, request: HttpRequest, error: TransportError
) -> ProviderCall:
    """Standard UNAVAILABLE result for a request that got no response. The error is evidence."""
    exchange = exchange_for_error(request, error)
    ev = Evidence.build(
        kind=EvidenceKind.HTTP,
        provider=provider,
        adapter_version=adapter_version,
        request_fingerprint=exchange.request_fingerprint,
        exchange_id=exchange.exchange_id,
        method=request.method,
        sanitized_url=exchange.sanitized_url,
        outcome=Outcome.UNAVAILABLE,
        unavailable_reason=error.reason,
        retrieved_at=error.retrieved_at,
    )
    return ProviderCall(
        result=LookupResult(
            provider=provider,
            query=query,
            outcome=Outcome.UNAVAILABLE,
            unavailable_reason=error.reason,
            evidence_ids=(ev.evidence_id,),
            message=error.reason.value,
        ),
        evidence=(ev,),
    )


class Provider(ABC):
    """Base class for Crossref, DataCite, OpenAlex, DBLP, arXiv (1.0) and planned providers."""

    #: Stable provider name (also the evidence ``provider`` value and config section name).
    name: ClassVar[str]
    #: Version of the request-building + response-mapping code; recorded in evidence.
    adapter_version: ClassVar[str]

    def __init__(self, transport: Transport, context: ProviderContext) -> None:
        self.transport = transport
        self.context = context

    @abstractmethod
    def capabilities(self) -> ProviderCapabilities:
        """Static description incl. rate-limit metadata; may depend on ``context.has_api_key``."""

    @abstractmethod
    def lookup_by_id(self, identifier: Identifier) -> ProviderCall:
        """Resolve one identifier. Unsupported identifier types => UNAVAILABLE(unsupported)."""

    def search(self, query: OutboundQuery) -> ProviderCall:
        """Bibliographic search from title (+ surnames, year). Default: UNAVAILABLE(unsupported)."""
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=Outcome.UNAVAILABLE,
                unavailable_reason=UnavailableReason.UNSUPPORTED,
                message=f"{self.name} does not support search",
            )
        )

    def lookup_batch(self, identifiers: tuple[Identifier, ...]) -> tuple[ProviderCall, ...]:
        """Batch lookup; default is sequential single lookups. Output order == input order."""
        return tuple(self.lookup_by_id(i) for i in identifiers)

    def lookup_related(self, identifier: Identifier) -> ProviderCall:
        """Relation follow-up lookup (``RetrievalMode.RELATION``, VERIFICATION_PROTOCOL.md 9.3):
        an identifier taken from another record's relation or link, not from the entry.

        The request is the one :meth:`lookup_by_id` sends (the retrieval mode is not part of
        a request fingerprint, so cache, snapshot and evidence are shared); only the query
        recorded on the result says ``relation``. Providers whose request builders take the
        mode override this to record it on the request as well."""
        return relation_call(self.lookup_by_id(identifier))

    def send_or_unavailable(self, query: OutboundQuery, request: HttpRequest) -> HttpResponse | ProviderCall:
        """Send ``request``; on TransportError return the standard recorded UNAVAILABLE call."""
        try:
            return self.transport.send(request)
        except TransportError as err:
            return transport_error_call(self.name, self.adapter_version, query, request, err)


class RegistrationAgencyResolver(ABC):
    """doi.org/ra: MUST be consulted before concluding that a DOI does not exist."""

    name: ClassVar[str] = "doi_ra"
    adapter_version: ClassVar[str]

    def __init__(
        self, transport: Transport, context: ProviderContext, *, probe: ResponseProbe | None = None
    ) -> None:
        self.transport = transport
        self.context = context
        #: Stored answers of this run's stack (cache or replayed snapshot), for reusing the
        #: per-DOI slices of earlier batch answers (FR-042). ``None``: always send batches.
        self.probe = probe

    @abstractmethod
    def resolve(self, dois: tuple[str, ...]) -> tuple[tuple[RaResult, ...], tuple[Evidence, ...]]:
        """Resolve RAs for normalized DOIs (sorted, batched, comma-separated). Output order == input."""


class DatasetAnswer(CPModel):
    """Rows of a local dataset for one key, plus the recorded lookup (snapshot entry)."""

    lookup: DatasetLookup
    rows: tuple[tuple[tuple[str, str], ...], ...] = Field(
        description="Each row as sorted (column, value) pairs; rows sorted. Its canonical JSON is the "
        "blob lookup.rows_sha256."
    )

    @model_validator(mode="after")
    def _sorted(self) -> DatasetAnswer:
        if any(list(r) != sorted(r) for r in self.rows) or list(self.rows) != sorted(self.rows):
            raise ValueError("rows and their columns must be sorted")
        if len(self.rows) != self.lookup.row_count:
            raise ValueError("row count mismatch")
        return self


@runtime_checkable
class DatasetIndex(Protocol):
    """Port to a local dataset (Retraction Watch CSV index, LTWA). Implemented in
    ``adapters.storage`` (live, records DatasetLookups into the snapshot) and
    ``snapshot.replay`` (answers from recorded lookups)."""

    def lookup(self, dataset: str, key: str) -> DatasetAnswer | None:
        """Rows for ``key``; None if the dataset is not installed (=> UNAVAILABLE(disabled))."""
        ...


class DatasetProvider(ABC):
    """Base class for providers backed by a local dataset (DATASET evidence), e.g. Retraction Watch."""

    name: ClassVar[str]
    adapter_version: ClassVar[str]
    dataset: ClassVar[str]

    def __init__(self, index: DatasetIndex, context: ProviderContext) -> None:
        self.index = index
        self.context = context

    @abstractmethod
    def capabilities(self) -> ProviderCapabilities:
        """Role DATASET; no search."""

    @abstractmethod
    def lookup_by_id(self, identifier: Identifier) -> ProviderCall:
        """Map dataset rows to records/notices; DATASET evidence cites ``answer.lookup.lookup_id``."""


def default_http_outcome(response: HttpResponse) -> tuple[Outcome | None, UnavailableReason | None]:
    """Generic status mapping. ``(None, None)`` means the provider must inspect the body (2xx/4xx).

    Providers decide NOT_FOUND themselves, because only they know which responses are a
    documented "no such record" (e.g. Crossref 404 text/plain) as opposed to an error page.
    """
    s = response.status
    if s == 429:
        return Outcome.UNAVAILABLE, UnavailableReason.RATE_LIMITED
    if s >= 500:
        return Outcome.UNAVAILABLE, UnavailableReason.SERVER_ERROR
    if s == 401:
        return Outcome.UNAVAILABLE, UnavailableReason.AUTH_REQUIRED
    if s == 403:
        return Outcome.UNAVAILABLE, UnavailableReason.BLOCKED
    if s == 202 or (300 <= s < 400):
        # DBLP answers 202 with an Anubis HTML challenge; redirects should have been followed.
        return (
            Outcome.UNAVAILABLE,
            UnavailableReason.ANTI_BOT if s == 202 else UnavailableReason.UNEXPECTED_RESPONSE,
        )
    return None, None
