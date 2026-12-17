"""The composed provider stacks of ARCHITECTURE.md section 9, end to end over respx.

online : Memo(PrivacyGuard(Recording(RunBudget(Caching(Retrying(RateLimited(Httpx)))))))
offline: Memo(PrivacyGuard(Recording(Caching(OfflineTerminal))))
"""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
import respx

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.http.cache import CachingTransport, OfflineTerminal
from citeproof.adapters.http.httpx_transport import USER_AGENT, HttpxTransport
from citeproof.adapters.http.ratelimit import GateState, RateLimitedTransport, RunBudgetTransport
from citeproof.adapters.http.retry import RetryingTransport
from citeproof.adapters.storage.cache_store import CacheStore
from citeproof.config.models import CacheConfig
from citeproof.errors import PrivacyViolation
from citeproof.model.enums import IdentifierType, UnavailableReason
from citeproof.model.provider import PrivacyPolicy
from citeproof.providers.base import RateHeaderRule, RateLimitPolicy
from citeproof.providers.transport import MemoTransport, PrivacyGuardTransport, Transport, TransportError
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder
from tests.support.factories import make_request
from tests.unit.http_transport.conftest import T0

URL = "https://api.crossref.example.org/works/10.1109/cvpr.2016.90"


@pytest.fixture
def mock() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        yield router


def online_stack(
    clock: FakeClock,
    store: CacheStore,
    sink: SnapshotBuilder,
    *,
    policy: RateLimitPolicy | None = None,
    provider: str = "crossref",
    budget: int | None = None,
    privacy: PrivacyPolicy | None = None,
) -> tuple[Transport, GateState]:
    state = GateState(provider, policy or RateLimitPolicy(min_interval_ms=200, backoff_base_ms=1000))
    http = HttpxTransport(clock=clock)
    gated = RateLimitedTransport(http, state, clock=clock, sleeper=clock)
    retrying = RetryingTransport(gated, state, clock=clock, sleeper=clock)
    caching = CachingTransport(retrying, store, CacheConfig(), offline=False)
    budgeted = RunBudgetTransport(caching, budget, clock=clock)
    recorded = RecordingTransport(budgeted, sink)
    return MemoTransport(PrivacyGuardTransport(recorded, privacy or PrivacyPolicy())), state


def offline_stack(clock: FakeClock, store: CacheStore, sink: SnapshotBuilder) -> Transport:
    caching = CachingTransport(OfflineTerminal(clock=clock), store, CacheConfig(), offline=True)
    return MemoTransport(PrivacyGuardTransport(RecordingTransport(caching, sink), PrivacyPolicy()))


def test_503_then_200_is_retried_recorded_and_cached(
    clock: FakeClock, cache_store: CacheStore, mock: respx.MockRouter
) -> None:
    route = mock.get(URL).mock(
        side_effect=[
            httpx.Response(503, headers={"server": "x"}, text="busy"),
            httpx.Response(
                200, headers={"content-type": "application/json", "set-cookie": "a=b"}, json={"ok": 1}
            ),
        ]
    )
    sink = SnapshotBuilder()
    stack, state = online_stack(clock, cache_store, sink)
    req = make_request()
    resp = stack.send(req)
    assert (resp.status, resp.attempts, resp.from_cache) == (200, 2, False)
    assert resp.headers == (("content-type", "application/json"),)
    assert route.call_count == 2 == state.attempts
    assert all(c.request.headers["user-agent"] == USER_AGENT for c in route.calls)
    (ex,) = sink.exchanges.values()
    assert (ex.status, ex.attempts, ex.from_cache) == (200, 2, False)
    # Same run, same request: memoised, nothing more sent or recorded.
    assert stack.send(req) is resp
    assert route.call_count == 2
    # Next run: served from the cache with the original retrieved_at.
    clock.sleep(600)
    sink2 = SnapshotBuilder()
    stack2, _ = online_stack(clock, cache_store, sink2)
    hit = stack2.send(req)
    assert hit.from_cache and hit.retrieved_at == resp.retrieved_at > T0
    assert route.call_count == 2
    (ex2,) = sink2.exchanges.values()
    assert ex2.from_cache and ex2.exchange_id == ex.exchange_id


def test_timeout_surfaces_recorded_and_uncached(
    clock: FakeClock, cache_store: CacheStore, mock: respx.MockRouter
) -> None:
    route = mock.get(URL).mock(side_effect=httpx.ReadTimeout("slow"))
    sink = SnapshotBuilder()
    stack, _ = online_stack(
        clock, cache_store, sink, policy=RateLimitPolicy(min_interval_ms=0, max_retries=2)
    )
    with pytest.raises(TransportError) as ei:
        stack.send(make_request())
    assert ei.value.reason is UnavailableReason.TIMEOUT
    assert route.call_count == 3
    (ex,) = sink.exchanges.values()
    assert ex.transport_error is UnavailableReason.TIMEOUT and ex.status is None
    assert cache_store.count() == 0
    # Memo: the same request in the same run gets the same outcome without a new attempt.
    with pytest.raises(TransportError):
        stack.send(make_request())
    assert route.call_count == 3


def test_429_beyond_cap_blocks_provider_and_is_not_cached(
    clock: FakeClock, cache_store: CacheStore, mock: respx.MockRouter
) -> None:
    mock.get(URL).mock(return_value=httpx.Response(429, headers={"retry-after": "86400"}))
    other = mock.get("https://api.crossref.example.org/works/10.1234/other").mock(
        return_value=httpx.Response(200)
    )
    sink = SnapshotBuilder()
    stack, _ = online_stack(clock, cache_store, sink)
    resp = stack.send(make_request())
    assert resp.status == 429 and resp.attempts == 1
    with pytest.raises(TransportError) as ei:
        stack.send(make_request(doi="10.1234/other"))
    assert ei.value.reason is UnavailableReason.RATE_LIMITED
    assert other.call_count == 0
    assert clock.sleeps == []
    assert cache_store.count() == 0
    reasons = sorted((e.status or 0, str(e.transport_error)) for e in sink.exchanges.values())
    assert reasons == [(0, "rate_limited"), (429, "None")]


def test_budget_header_and_run_budget(
    clock: FakeClock, cache_store: CacheStore, mock: respx.MockRouter
) -> None:
    base = "https://api.openalex.example.org/works/"
    mock.get(base + "10.1234/a").mock(
        return_value=httpx.Response(200, headers={"x-ratelimit-remaining-usd": "0"}, json={})
    )
    b = mock.get(base + "10.1234/b").mock(return_value=httpx.Response(200, json={}))
    rule = RateHeaderRule(header="x-ratelimit-remaining-usd", meaning="remaining", action="budget_exhausted")
    sink = SnapshotBuilder()
    stack, _ = online_stack(
        clock,
        cache_store,
        sink,
        provider="openalex",
        policy=RateLimitPolicy(min_interval_ms=0, header_rules=(rule,)),
    )
    assert stack.send(make_request("openalex", doi="10.1234/a")).status == 200
    with pytest.raises(TransportError) as ei:
        stack.send(make_request("openalex", doi="10.1234/b"))
    assert ei.value.reason is UnavailableReason.BUDGET_EXHAUSTED
    assert b.call_count == 0

    sink2 = SnapshotBuilder()
    stack2, _ = online_stack(clock, cache_store, sink2, provider="openalex", budget=1)
    assert stack2.send(make_request("openalex", doi="10.1234/a")).from_cache  # counts as one request
    with pytest.raises(TransportError) as ei2:
        stack2.send(make_request("openalex", doi="10.1234/b"))
    assert ei2.value.reason is UnavailableReason.RUN_BUDGET_EXHAUSTED
    assert sorted(str(e.transport_error) for e in sink2.exchanges.values()) == [
        "None",
        "run_budget_exhausted",
    ]


def test_offline_stack_uses_cache_and_records_misses(
    clock: FakeClock, cache_store: CacheStore, mock: respx.MockRouter
) -> None:
    mock.get(URL).mock(return_value=httpx.Response(200, json={"ok": 1}))
    online, _ = online_stack(clock, cache_store, SnapshotBuilder())
    online.send(make_request())
    with respx.mock(assert_all_mocked=True, assert_all_called=False):  # any network use would fail
        sink = SnapshotBuilder()
        offline = offline_stack(clock, cache_store, sink)
        assert offline.send(make_request()).from_cache
        with pytest.raises(TransportError) as ei:
            offline.send(make_request(doi="10.1234/missing"))
        assert ei.value.reason is UnavailableReason.OFFLINE
    assert sorted(str(e.transport_error) for e in sink.exchanges.values()) == ["None", "offline"]


def test_privacy_guard_refuses_before_anything_is_sent(
    clock: FakeClock, cache_store: CacheStore, mock: respx.MockRouter
) -> None:
    route = mock.get(URL).mock(return_value=httpx.Response(200))
    sink = SnapshotBuilder()
    stack, _ = online_stack(
        clock, cache_store, sink, privacy=PrivacyPolicy(allowed_identifier_types=(IdentifierType.ARXIV,))
    )
    with pytest.raises(PrivacyViolation):
        stack.send(make_request())
    assert route.call_count == 0 and not sink.exchanges
