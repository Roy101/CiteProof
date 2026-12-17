"""Live OpenAlex checks (``network`` marker; ``CITEPROOF_LIVE=1`` to run).

Tri-state invariants and mapped-path presence only, never volatile metadata. Requests go
through ``Memo(PrivacyGuard(Retrying(RateLimited(Httpx))))`` with the provider's own pacing
and at most one retry; four requests in total (one is a metered search, $0.001 keyless).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from citeproof.adapters.clock import SystemClock
from citeproof.adapters.http.httpx_transport import HttpxTransport
from citeproof.adapters.http.ratelimit import GateState, RateLimitedTransport
from citeproof.adapters.http.retry import RetryingTransport
from citeproof.model.enums import Confidence, IdentifierType, Outcome, RetrievalMode, UnavailableReason
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import OutboundQuery, PrivacyPolicy
from citeproof.providers.base import ProviderCall, ProviderContext
from citeproof.providers.openalex import NOT_FOUND_SINGLETON, SEARCH_NO_RESULTS, OpenAlexProvider
from citeproof.providers.transport import MemoTransport, PrivacyGuardTransport

pytestmark = pytest.mark.network

#: Failures that must never be read as a fact about the work.
_TRANSIENT = {
    UnavailableReason.RATE_LIMITED,
    UnavailableReason.BUDGET_EXHAUSTED,
    UnavailableReason.SERVER_ERROR,
    UnavailableReason.TIMEOUT,
    UnavailableReason.NETWORK_ERROR,
}


@pytest.fixture(scope="module")
def provider() -> Iterator[OpenAlexProvider]:
    clock = SystemClock()
    http = HttpxTransport(clock=clock)
    ctx = ProviderContext(tool_version="0.1.0")
    policy = OpenAlexProvider(http, ctx).capabilities().rate_limit
    state = GateState("openalex", policy.model_copy(update={"max_retries": 1, "max_retry_after_s": 10}))
    gated = RateLimitedTransport(http, state, clock=clock, sleeper=clock)
    stack = MemoTransport(
        PrivacyGuardTransport(RetryingTransport(gated, state, clock=clock, sleeper=clock), PrivacyPolicy())
    )
    yield OpenAlexProvider(stack, ctx)
    http.close()


def _check_unavailable(call: ProviderCall) -> None:
    assert call.result.unavailable_reason in _TRANSIENT, call.result
    assert all(e.not_found_rule is None for e in call.evidence)


def _check_evidence(call: ProviderCall) -> None:
    for ev in call.evidence:
        assert ev.provider == "openalex" and ev.evidence_id == ev.expected_id()
        assert ev.sanitized_url is not None and "api_key" not in ev.sanitized_url


def test_known_doi_is_found_with_mapped_paths(provider: OpenAlexProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value="10.1038/nature14539"))
    _check_evidence(call)
    if call.result.outcome is Outcome.UNAVAILABLE:
        _check_unavailable(call)
        pytest.skip(f"openalex unavailable: {call.result.unavailable_reason}")
    assert call.result.outcome is Outcome.FOUND
    (rec,) = call.result.records
    assert rec.identifiers.doi == "10.1038/nature14539"
    assert rec.identifiers.openalex is not None
    paths = set(call.evidence[0].json_paths_used)
    assert {"$.id", "$.doi", "$.title", "$.publication_year"} <= paths
    assert any(p.startswith("$.authorships[") for p in paths)
    assert rec.title and rec.authors and rec.issued is not None


def test_unregistered_doi_is_never_found(provider: OpenAlexProvider) -> None:
    call = provider.lookup_by_id(
        Identifier(type=IdentifierType.DOI, value="10.9999/citeproof-live-absent-0001")
    )
    _check_evidence(call)
    assert call.result.outcome is not Outcome.FOUND
    if call.result.outcome is Outcome.NOT_FOUND:
        assert call.evidence[0].not_found_rule == NOT_FOUND_SINGLETON
        assert call.evidence[0].http_status == 404
    else:
        _check_unavailable(call)


def test_retracted_work_keeps_its_flags(provider: OpenAlexProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value="10.1016/s0140-6736(97)11096-0"))
    _check_evidence(call)
    if call.result.outcome is Outcome.UNAVAILABLE:
        _check_unavailable(call)
        pytest.skip(f"openalex unavailable: {call.result.unavailable_reason}")
    (rec,) = call.result.records
    assert "is_retracted" in rec.flags
    assert rec.updates, "pull_notice_works no longer mapped"


def test_fabricated_title_search_is_never_found(provider: OpenAlexProvider) -> None:
    query = OutboundQuery(
        provider="openalex",
        mode=RetrievalMode.SEARCH,
        title="Quantum gradient flows for hyperbolic sheaf transformers in marine phenology",
        title_confidence=Confidence.HIGH,
    )
    call = provider.search(query)
    _check_evidence(call)
    assert dict(provider.search_request(call.result.query).params)["include_pulled"] == "true"
    if call.result.outcome is Outcome.NOT_FOUND:
        (ev,) = call.evidence
        assert ev.not_found_rule == SEARCH_NO_RESULTS and ev.http_status == 200
        assert ev.query_interpretation, "meta.x_query.oql is no longer reported"
    else:
        assert call.result.outcome is Outcome.UNAVAILABLE
        _check_unavailable(call)
