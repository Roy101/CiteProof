"""Live DataCite checks (``network`` marker, opt-in with ``CITEPROOF_LIVE=1``).

They assert only tri-state invariants and that the mapped JSON paths exist, never volatile
metadata. Requests go through ``Memo(PrivacyGuard(Recording(Retrying(RateLimited(Httpx)))))``
with DataCite's own pacing.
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
from citeproof.providers.datacite import DataCiteProvider
from citeproof.providers.transport import FixtureTransport, MemoTransport, PrivacyGuardTransport
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder

pytestmark = pytest.mark.network
CTX = ProviderContext(tool_version="0.1.0")


@pytest.fixture(scope="module")
def provider() -> Iterator[DataCiteProvider]:
    clock = SystemClock()
    policy = DataCiteProvider(FixtureTransport({}), CTX).capabilities().rate_limit
    state = GateState("datacite", policy.model_copy(update={"max_retries": 1, "max_retry_after_s": 10}))
    http = HttpxTransport(clock=clock)
    gated = RateLimitedTransport(http, state, clock=clock, sleeper=clock)
    stack = MemoTransport(
        PrivacyGuardTransport(
            RecordingTransport(
                RetryingTransport(gated, state, clock=clock, sleeper=clock), SnapshotBuilder()
            ),
            PrivacyPolicy(),
        )
    )
    yield DataCiteProvider(stack, CTX)
    http.close()


def _check(call: ProviderCall) -> None:
    if call.result.outcome is Outcome.UNAVAILABLE:
        reason = call.result.unavailable_reason
        assert reason is not UnavailableReason.UNEXPECTED_RESPONSE, "the live response no longer maps"
        pytest.skip(f"datacite unavailable: {reason}")


def test_live_arxiv_doi_found(provider: DataCiteProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value="10.48550/arxiv.1706.03762"))
    _check(call)
    assert call.result.outcome is Outcome.FOUND
    (rec,) = call.result.records
    assert rec.identifiers.arxiv == "1706.03762"
    assert rec.title and rec.authors and rec.issued is not None
    assert "$.data.attributes.titles[0].title" in rec.evidence.json_paths


def test_live_arxiv_id_via_10_48550(provider: DataCiteProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.ARXIV, value="hep-th/9711200"))
    _check(call)
    assert call.result.outcome is Outcome.FOUND
    (rec,) = call.result.records
    assert rec.relations, "IsVersionOf to the journal DOI is expected"


def test_live_unregistered_doi_not_found(provider: DataCiteProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value="10.9999/doesnotexist.xyz"))
    _check(call)
    assert call.result.outcome is Outcome.NOT_FOUND
    assert call.evidence[0].not_found_rule == "datacite.404_json@1"


def test_live_search(provider: DataCiteProvider) -> None:
    q = OutboundQuery(
        provider="datacite",
        mode=RetrievalMode.SEARCH,
        title="Attention Is All You Need",
        title_confidence=Confidence.HIGH,
    )
    call = provider.search(q, arxiv_only=True)
    _check(call)
    assert call.result.outcome is Outcome.FOUND
    assert all(r.identifiers.doi for r in call.result.records)
