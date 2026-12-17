"""Live Crossref checks (``network`` marker; opt-in with ``CITEPROOF_LIVE=1``).

They assert tri-state invariants, the presence of mapped JSON paths and the absence of an
anti-bot misclassification only, never volatile metadata values. Keyless (public pool),
paced by the provider's own RateLimitPolicy through the real transport stack, at most 4
requests in total. Run with ``CITEPROOF_LIVE=1 .venv/bin/pytest -m network tests/live/providers_crossref``.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from citeproof.adapters.clock import SystemClock
from citeproof.adapters.http.httpx_transport import HttpxTransport
from citeproof.adapters.http.ratelimit import GateState, RateLimitedTransport
from citeproof.model.enums import Confidence, IdentifierType, Outcome, RetrievalMode
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import OutboundQuery, PrivacyPolicy
from citeproof.providers.base import ProviderContext
from citeproof.providers.crossref import LOOKUP_NOT_FOUND_RULE, CrossrefProvider
from citeproof.providers.transport import MemoTransport, PrivacyGuardTransport

pytestmark = pytest.mark.network


@pytest.fixture(scope="module")
def provider() -> Iterator[CrossrefProvider]:
    clock = SystemClock()
    http = HttpxTransport(clock=clock)
    ctx = ProviderContext(tool_version="0.1.0")
    caps = CrossrefProvider(http, ctx).capabilities()
    gated = RateLimitedTransport(http, GateState("crossref", caps.rate_limit), clock=clock, sleeper=clock)
    yield CrossrefProvider(MemoTransport(PrivacyGuardTransport(gated, PrivacyPolicy())), ctx)


def _found_or_unavailable(outcome: Outcome) -> bool:
    return outcome in (Outcome.FOUND, Outcome.UNAVAILABLE)


def test_lookup_registered_doi(provider: CrossrefProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value="10.1016/s0140-6736(97)11096-0"))
    assert _found_or_unavailable(call.result.outcome)
    if call.result.outcome is Outcome.FOUND:
        rec = call.result.records[0]
        assert rec.provider_record_id == "10.1016/s0140-6736(97)11096-0"
        paths = set(call.evidence[0].json_paths_used)
        assert {"$.message.DOI", "$.message.title", "$.message.type", "$.message.author"} <= paths
        assert "$.message['updated-by']" in paths  # the retraction notices are still mapped
        assert rec.updates and rec.title


def test_lookup_unregistered_doi_is_documented_not_found(provider: CrossrefProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value="10.9999/doesnotexist.xyz"))
    assert call.result.outcome in (Outcome.NOT_FOUND, Outcome.UNAVAILABLE)
    if call.result.outcome is Outcome.NOT_FOUND:
        assert call.evidence[0].not_found_rule == LOOKUP_NOT_FOUND_RULE
        assert call.evidence[0].http_status == 404


def test_search_maps_items(provider: CrossrefProvider) -> None:
    q = OutboundQuery(
        provider="crossref",
        mode=RetrievalMode.SEARCH,
        title="Deep Residual Learning for Image Recognition",
        title_confidence=Confidence.EXACT,
        author_surnames=("He",),
        year=2016,
    )
    call = provider.search(q)
    assert _found_or_unavailable(call.result.outcome)
    if call.result.outcome is Outcome.FOUND:
        assert 1 <= len(call.result.records) <= 10
        assert "$.message.items[*].DOI" in call.evidence[0].json_paths_used
        assert all(r.evidence.json_paths for r in call.result.records)
