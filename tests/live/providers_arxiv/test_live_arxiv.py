"""Live arXiv export API checks (``network`` marker, opt-in with ``CITEPROOF_LIVE=1``).

Two requests, paced at arXiv's one request per three seconds on one connection. arXiv's
429 ("Rate exceeded.") is common and must map to UNAVAILABLE(rate_limited); the test then
skips. Only tri-state invariants and mapped paths are asserted.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from citeproof.adapters.clock import SystemClock
from citeproof.adapters.http.httpx_transport import HttpxTransport
from citeproof.adapters.http.ratelimit import GateState, RateLimitedTransport
from citeproof.model.enums import IdentifierType, Outcome, UnavailableReason
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import PrivacyPolicy
from citeproof.providers.arxiv import ArxivProvider
from citeproof.providers.base import ProviderCall, ProviderContext
from citeproof.providers.transport import FixtureTransport, MemoTransport, PrivacyGuardTransport

pytestmark = pytest.mark.network
CTX = ProviderContext(tool_version="0.1.0")


@pytest.fixture(scope="module")
def provider() -> Iterator[ArxivProvider]:
    clock = SystemClock()
    policy = ArxivProvider(FixtureTransport({}), CTX).capabilities().rate_limit
    http = HttpxTransport(clock=clock)
    gated = RateLimitedTransport(http, GateState("arxiv", policy), clock=clock, sleeper=clock)
    yield ArxivProvider(MemoTransport(PrivacyGuardTransport(gated, PrivacyPolicy())), CTX)
    http.close()


def _check(call: ProviderCall) -> None:
    if call.result.outcome is Outcome.UNAVAILABLE:
        reason = call.result.unavailable_reason
        assert reason is not UnavailableReason.UNEXPECTED_RESPONSE, "the live response no longer maps"
        pytest.skip(f"arxiv unavailable: {reason}")


def test_live_found(provider: ArxivProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.ARXIV, value="1706.03762"))
    _check(call)
    assert call.result.outcome is Outcome.FOUND
    (rec,) = call.result.records
    assert rec.identifiers.arxiv == "1706.03762" and rec.identifiers.arxiv_version is not None
    assert rec.title and rec.authors and rec.issued is not None
    assert "/atom:feed/atom:entry[1]/atom:title" in rec.evidence.json_paths


def test_live_unknown_id_not_found(provider: ArxivProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.ARXIV, value="2412.99999"))
    _check(call)
    assert call.result.outcome is Outcome.NOT_FOUND
    assert call.evidence[0].not_found_rule == "arxiv.total_results_zero@1"
