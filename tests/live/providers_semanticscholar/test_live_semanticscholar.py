"""Live Semantic Scholar checks (``network`` marker; opt-in with ``CITEPROOF_LIVE=1``).

They assert tri-state invariants and the presence of mapped JSON paths only, never volatile
metadata values. Keyless, paced and retried by the provider's own RateLimitPolicy through
the real transport stack (Retrying over RateLimited over Httpx). The keyless pool answers
429 most of the time (docs/research/03 section 2.2), so UNAVAILABLE(rate_limited) is an
accepted answer everywhere; NOT_FOUND must never come from a 429. Run with
``CITEPROOF_LIVE=1 .venv/bin/pytest -m network tests/live/providers_semanticscholar``.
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
from citeproof.providers.semanticscholar import (
    LOOKUP_NOT_FOUND_RULE,
    SEARCH_NOT_FOUND_RULE,
    SemanticScholarProvider,
)
from citeproof.providers.transport import MemoTransport, PrivacyGuardTransport

pytestmark = pytest.mark.network


@pytest.fixture(scope="module")
def provider() -> Iterator[SemanticScholarProvider]:
    clock = SystemClock()
    http = HttpxTransport(clock=clock)
    ctx = ProviderContext(tool_version="0.1.0")
    caps = SemanticScholarProvider(http, ctx).capabilities()
    state = GateState("semanticscholar", caps.rate_limit)
    gated = RateLimitedTransport(http, state, clock=clock, sleeper=clock)
    retrying = RetryingTransport(gated, state, clock=clock, sleeper=clock)
    yield SemanticScholarProvider(MemoTransport(PrivacyGuardTransport(retrying, PrivacyPolicy())), ctx)


def _unavailable_is_transient(call: ProviderCall) -> None:
    if call.result.outcome is Outcome.UNAVAILABLE:
        assert call.result.unavailable_reason in (
            UnavailableReason.RATE_LIMITED,
            UnavailableReason.SERVER_ERROR,
            UnavailableReason.TIMEOUT,
            UnavailableReason.NETWORK_ERROR,
        )
    for ev in call.evidence:
        if ev.http_status == 429:
            assert ev.outcome is Outcome.UNAVAILABLE


def test_lookup_doi(provider: SemanticScholarProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value="10.1109/cvpr.2016.90"))
    assert call.result.outcome in (Outcome.FOUND, Outcome.UNAVAILABLE)
    _unavailable_is_transient(call)
    if call.result.outcome is Outcome.FOUND:
        (rec,) = call.result.records
        assert rec.identifiers.doi == "10.1109/cvpr.2016.90" and rec.identifiers.s2
        assert {"$.paperId", "$.externalIds", "$.title", "$.authors"} <= set(call.evidence[0].json_paths_used)


def test_lookup_unknown_doi_is_documented_not_found(provider: SemanticScholarProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value="10.9999/doesnotexist.xyz"))
    assert call.result.outcome in (Outcome.NOT_FOUND, Outcome.UNAVAILABLE)
    _unavailable_is_transient(call)
    if call.result.outcome is Outcome.NOT_FOUND:
        assert call.evidence[0].not_found_rule == LOOKUP_NOT_FOUND_RULE
        assert call.evidence[0].http_status == 404


def test_match_search(provider: SemanticScholarProvider) -> None:
    q = OutboundQuery(
        provider="semanticscholar",
        mode=RetrievalMode.SEARCH,
        title="Attention Is All You Need",
        title_confidence=Confidence.EXACT,
    )
    call = provider.search(q)
    assert call.result.outcome in (Outcome.FOUND, Outcome.UNAVAILABLE)
    _unavailable_is_transient(call)
    if call.result.outcome is Outcome.FOUND:
        assert len(call.result.records) == 1
        assert "$.data[*].paperId" in call.evidence[0].json_paths_used


def test_match_search_fabricated_title(provider: SemanticScholarProvider) -> None:
    q = OutboundQuery(
        provider="semanticscholar",
        mode=RetrievalMode.SEARCH,
        title="Quantum gradient flows for hyperbolic sheaf transformers in marine phenology",
        title_confidence=Confidence.EXACT,
    )
    call = provider.search(q)
    assert call.result.outcome in (Outcome.NOT_FOUND, Outcome.UNAVAILABLE)
    _unavailable_is_transient(call)
    if call.result.outcome is Outcome.NOT_FOUND:
        assert call.evidence[0].not_found_rule == SEARCH_NOT_FOUND_RULE
