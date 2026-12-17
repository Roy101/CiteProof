"""Live DBLP checks (``network`` marker; ``CITEPROOF_LIVE=1`` to run).

Tri-state invariants, mapped-path presence and the absence of anti-bot pages (the
``app=`` parameter must keep working), never volatile metadata. Requests go through
``Memo(PrivacyGuard(Retrying(RateLimited(Httpx))))`` with DBLP's pacing (1.5 s) and at
most one retry; three requests in total.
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
from citeproof.providers.dblp import NOT_FOUND_KEY, DblpProvider
from citeproof.providers.transport import MemoTransport, PrivacyGuardTransport

pytestmark = pytest.mark.network

_TRANSIENT = {
    UnavailableReason.RATE_LIMITED,
    UnavailableReason.SERVER_ERROR,
    UnavailableReason.TIMEOUT,
    UnavailableReason.NETWORK_ERROR,
}


@pytest.fixture(scope="module")
def provider() -> Iterator[DblpProvider]:
    clock = SystemClock()
    http = HttpxTransport(clock=clock)
    ctx = ProviderContext(tool_version="0.1.0")
    policy = DblpProvider(http, ctx).capabilities().rate_limit
    state = GateState("dblp", policy.model_copy(update={"max_retries": 1, "max_retry_after_s": 10}))
    gated = RateLimitedTransport(http, state, clock=clock, sleeper=clock)
    stack = MemoTransport(
        PrivacyGuardTransport(RetryingTransport(gated, state, clock=clock, sleeper=clock), PrivacyPolicy())
    )
    yield DblpProvider(stack, ctx)
    http.close()


def _settle(call: ProviderCall) -> None:
    """An UNAVAILABLE answer must be a transient failure, never an anti-bot page (app= works)."""
    assert call.result.unavailable_reason is not UnavailableReason.ANTI_BOT, "DBLP served an anti-bot page"
    assert call.result.unavailable_reason in _TRANSIENT, call.result
    pytest.skip(f"dblp unavailable: {call.result.unavailable_reason}")


def test_record_lookup_maps_paths_and_strips_suffix(provider: DblpProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.DBLP, value="conf/dac/ZhangYY21"))
    if call.result.outcome is Outcome.UNAVAILABLE:
        _settle(call)
    assert call.result.outcome is Outcome.FOUND
    (rec,) = call.result.records
    assert rec.identifiers.dblp == "conf/dac/ZhangYY21"
    assert {"/dblp/inproceedings/title", "/dblp/inproceedings/author", "/dblp/inproceedings/year"} <= set(
        call.evidence[0].json_paths_used
    )
    assert all(p.dblp_homonym_suffix is None or p.raw.endswith(p.dblp_homonym_suffix) for p in rec.authors)
    assert all(not (p.family or "").isdigit() for p in rec.authors)
    assert rec.title is not None and not rec.title.endswith(".")


def test_unknown_key_is_never_found(provider: DblpProvider) -> None:
    call = provider.lookup_by_id(
        Identifier(type=IdentifierType.DBLP, value="conf/nips/CiteProofLiveAbsent17")
    )
    assert call.result.outcome is not Outcome.FOUND
    if call.result.outcome is Outcome.UNAVAILABLE:
        _settle(call)
    assert call.evidence[0].not_found_rule == NOT_FOUND_KEY
    assert call.evidence[0].http_status == 404


def test_search_finds_a_known_paper(provider: DblpProvider) -> None:
    query = OutboundQuery(
        provider="dblp",
        mode=RetrievalMode.SEARCH,
        title="Attention is All you Need",
        title_confidence=Confidence.HIGH,
        author_surnames=("Vaswani",),
    )
    call = provider.search(query)
    if call.result.outcome is Outcome.UNAVAILABLE:
        _settle(call)
    assert call.result.outcome is Outcome.FOUND
    paths = set(call.evidence[0].json_paths_used)
    assert "$.result.hits.hit[0].info.key" in paths and "$.result.hits.hit[0].info.title" in paths
    assert all(r.identifiers.dblp == r.provider_record_id for r in call.result.records)
    assert all(r.title is None or not r.title.endswith(".") for r in call.result.records)
