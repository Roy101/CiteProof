"""RateLimitedTransport, GateState, header rules and the run budget (FakeClock only)."""

from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.http.ratelimit import (
    GateState,
    RateLimitedTransport,
    RunBudgetTransport,
    effective_policy,
    is_list_request,
    parse_duration_s,
    parse_retry_after,
)
from citeproof.config.models import ProviderConfig
from citeproof.model.enums import UnavailableReason
from citeproof.providers.base import RateHeaderRule, RateLimitPolicy
from citeproof.providers.transport import HttpRequest, HttpResponse, TransportError
from tests.support.factories import make_doi_query, make_request, make_search_query
from tests.unit.http_transport.conftest import T0, ScriptedTransport


def _gate(
    clock: FakeClock, inner: ScriptedTransport, policy: RateLimitPolicy, provider: str = "crossref"
) -> RateLimitedTransport:
    return RateLimitedTransport(inner, GateState(provider, policy), clock=clock, sleeper=clock)


def _search(provider: str = "crossref", title: str = "Deep residual learning") -> HttpRequest:
    return HttpRequest(
        provider=provider,
        url=f"https://api.{provider}.example.org/works",
        params=(("query.bibliographic", title),),
        queries=(make_search_query(provider, title=title),),
    )


# --------------------------------------------------------------------------- parsing


def test_parse_retry_after_seconds_and_http_date() -> None:
    assert parse_retry_after("5", T0) == 5.0
    assert parse_retry_after(" 0 ", T0) == 0.0
    later = T0 + timedelta(seconds=30)
    assert parse_retry_after(later.strftime("%a, %d %b %Y %H:%M:%S GMT"), T0) == 30.0
    earlier = T0 - timedelta(seconds=30)
    assert parse_retry_after(earlier.strftime("%a, %d %b %Y %H:%M:%S GMT"), T0) == 0.0
    assert parse_retry_after(None, T0) is None
    assert parse_retry_after("", T0) is None
    assert parse_retry_after("soon", T0) is None
    assert parse_retry_after("-3", T0) is None


def test_parse_duration() -> None:
    assert parse_duration_s("1s") == 1.0
    assert parse_duration_s("60") == 60.0
    assert parse_duration_s("500ms") == 0.5
    assert parse_duration_s("2m") == 120.0
    assert parse_duration_s("1h") == 3600.0
    assert parse_duration_s("fast") is None


def test_is_list_request() -> None:
    assert not is_list_request(make_request())
    assert is_list_request(_search())
    batch = make_request(
        queries=(make_doi_query("crossref", "10.1234/a"), make_doi_query("crossref", "10.1234/b")),
    )
    assert is_list_request(batch)


def test_effective_policy_only_tightens() -> None:
    base = RateLimitPolicy(min_interval_ms=200, search_min_interval_ms=1000, max_retries=3)
    assert effective_policy(base, None) is base
    assert effective_policy(base, ProviderConfig()) is base
    tighter = effective_policy(base, ProviderConfig(min_interval_ms=500, max_retries=1))
    assert (tighter.min_interval_ms, tighter.search_min_interval_ms, tighter.max_retries) == (500, 1000, 1)
    looser = effective_policy(base, ProviderConfig(min_interval_ms=10, max_retries=9))
    assert (looser.min_interval_ms, looser.search_min_interval_ms, looser.max_retries) == (200, 1000, 3)


def test_unsupported_header_rule_combination_is_rejected() -> None:
    policy = RateLimitPolicy(
        min_interval_ms=0,
        header_rules=(
            RateHeaderRule(header="x-ratelimit-limit", meaning="limit", action="budget_exhausted"),
        ),
    )
    with pytest.raises(ValueError, match="not supported"):
        GateState("crossref", policy)


# --------------------------------------------------------------------------- pacing


def test_min_interval_spaces_request_starts(clock: FakeClock) -> None:
    inner = ScriptedTransport(clock, [200])
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=1500))
    for doi in ("10.1234/a", "10.1234/b", "10.1234/c"):
        assert gate.send(make_request(doi=doi)).status == 200
    assert [t for _, t in inner.calls] == [0.0, 1.5, 3.0]
    assert clock.sleeps == [1.5, 1.5]
    assert gate.state.attempts == 3


def test_search_calls_have_their_own_interval(clock: FakeClock) -> None:
    inner = ScriptedTransport(clock, [200])
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=200, search_min_interval_ms=1000))
    gate.send(make_request(doi="10.1234/a"))  # t=0
    gate.send(_search(title="one"))  # t=0.2 (single interval since the lookup)
    gate.send(make_request(doi="10.1234/b"))  # t=0.4
    gate.send(_search(title="two"))  # t=1.2 (list interval since the first search)
    assert [round(t, 6) for _, t in inner.calls] == [0.0, 0.2, 0.4, 1.2]


def test_request_for_another_provider_is_refused(clock: FakeClock) -> None:
    gate = _gate(clock, ScriptedTransport(clock, [200]), RateLimitPolicy(min_interval_ms=0))
    with pytest.raises(ValueError, match="gate of 'crossref'"):
        gate.send(make_request(provider="datacite"))


def test_transport_error_releases_the_slot(clock: FakeClock) -> None:
    inner = ScriptedTransport(clock, [UnavailableReason.TIMEOUT, 200])
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=0, max_concurrency=1))
    with pytest.raises(TransportError) as ei:
        gate.send(make_request())
    assert ei.value.reason is UnavailableReason.TIMEOUT
    assert gate.state.in_flight == 0
    assert gate.send(make_request()).status == 200


# --------------------------------------------------------------------------- 429 / Retry-After


def test_429_with_retry_after_blocks_the_whole_provider(clock: FakeClock) -> None:
    inner = ScriptedTransport(clock, [(429, [("Retry-After", "5")]), 200])
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=0))
    assert gate.send(make_request(doi="10.1234/a")).status == 429
    # A DIFFERENT request of the same provider waits for the block.
    assert gate.send(make_request(doi="10.1234/b")).status == 200
    assert clock.sleeps == [5.0]
    assert inner.calls[1][1] == 5.0


def test_429_without_retry_after_blocks_for_backoff_base(clock: FakeClock) -> None:
    inner = ScriptedTransport(clock, [429, 200])
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=0, backoff_base_ms=2000))
    gate.send(make_request(doi="10.1234/a"))
    gate.send(make_request(doi="10.1234/b"))
    assert clock.sleeps == [2.0]


def test_retry_after_ignored_when_not_honoured(clock: FakeClock) -> None:
    inner = ScriptedTransport(clock, [(429, [("retry-after", "30")]), 200])
    policy = RateLimitPolicy(min_interval_ms=0, honour_retry_after=False, backoff_base_ms=1000)
    gate = _gate(clock, inner, policy)
    gate.send(make_request(doi="10.1234/a"))
    gate.send(make_request(doi="10.1234/b"))
    assert clock.sleeps == [1.0]


def test_503_retry_after_blocks_too(clock: FakeClock) -> None:
    inner = ScriptedTransport(clock, [(503, [("retry-after", "3")]), 200])
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=0))
    gate.send(make_request(doi="10.1234/a"))
    gate.send(make_request(doi="10.1234/b"))
    assert clock.sleeps == [3.0]


def test_block_beyond_cap_fails_fast_without_sleeping(clock: FakeClock) -> None:
    inner = ScriptedTransport(clock, [(429, [("retry-after", "7200")]), 200])
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=0, max_retry_after_s=60))
    assert gate.send(make_request(doi="10.1234/a")).status == 429
    with pytest.raises(TransportError) as ei:
        gate.send(make_request(doi="10.1234/b"))
    assert ei.value.reason is UnavailableReason.RATE_LIMITED
    assert ei.value.retrieved_at == clock.now()
    assert clock.sleeps == []
    assert len(inner.calls) == 1
    # Once (fake) time has passed the block, the provider is usable again.
    clock.sleep(7200)
    assert gate.send(make_request(doi="10.1234/c")).status == 200


# --------------------------------------------------------------------------- header rules

_OPENALEX_BUDGET = RateHeaderRule(
    header="x-ratelimit-remaining-usd", meaning="remaining", action="budget_exhausted", threshold=0
)


def test_openalex_budget_header_exhausts_the_provider(clock: FakeClock) -> None:
    inner = ScriptedTransport(
        clock,
        [(200, [("x-ratelimit-remaining-usd", "0.0001")]), (200, [("x-ratelimit-remaining-usd", "0")]), 200],
    )
    gate = _gate(
        clock,
        inner,
        RateLimitPolicy(min_interval_ms=0, header_rules=(_OPENALEX_BUDGET,)),
        provider="openalex",
    )
    assert gate.send(make_request("openalex", doi="10.1234/a")).status == 200
    assert not gate.state.budget_exhausted
    # The response that reports exhaustion is still a valid answer ...
    assert gate.send(make_request("openalex", doi="10.1234/b")).status == 200
    assert gate.state.budget_exhausted
    # ... but nothing more is sent for this provider in this run.
    with pytest.raises(TransportError) as ei:
        gate.send(make_request("openalex", doi="10.1234/c"))
    assert ei.value.reason is UnavailableReason.BUDGET_EXHAUSTED
    assert len(inner.calls) == 2


def test_unparseable_budget_header_is_ignored(clock: FakeClock) -> None:
    inner = ScriptedTransport(clock, [(200, [("x-ratelimit-remaining-usd", "n/a")])])
    gate = _gate(
        clock,
        inner,
        RateLimitPolicy(min_interval_ms=0, header_rules=(_OPENALEX_BUDGET,)),
        provider="openalex",
    )
    gate.send(make_request("openalex"))
    assert not gate.state.budget_exhausted


def test_crossref_limit_and_interval_tighten_spacing(clock: FakeClock) -> None:
    rules = (
        RateHeaderRule(header="x-rate-limit-limit", meaning="limit", action="tighten_interval"),
        RateHeaderRule(header="x-rate-limit-interval", meaning="interval", action="tighten_interval"),
    )
    inner = ScriptedTransport(clock, [(200, [("x-rate-limit-limit", "2"), ("x-rate-limit-interval", "1s")])])
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=200, header_rules=rules))
    gate.send(make_request(doi="10.1234/a"))
    gate.send(make_request(doi="10.1234/b"))
    assert clock.sleeps == [0.5]
    # A header allowing more than the built-in pacing never loosens it.
    inner2 = ScriptedTransport(
        clock, [(200, [("x-rate-limit-limit", "50"), ("x-rate-limit-interval", "1s")])]
    )
    gate2 = _gate(clock, inner2, RateLimitPolicy(min_interval_ms=200, header_rules=rules))
    gate2.send(make_request(doi="10.1234/a"))
    assert gate2.state.min_interval_s == pytest.approx(0.2)


def test_concurrency_header_only_tightens(clock: FakeClock) -> None:
    rule = RateHeaderRule(header="x-concurrency-limit", meaning="concurrency", action="set_concurrency")
    inner = ScriptedTransport(
        clock, [(200, [("x-concurrency-limit", "2")]), (200, [("x-concurrency-limit", "9")])]
    )
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=0, max_concurrency=4, header_rules=(rule,)))
    gate.send(make_request(doi="10.1234/a"))
    assert gate.state.max_concurrency == 2
    gate.send(make_request(doi="10.1234/b"))
    assert gate.state.max_concurrency == 2


def test_remaining_pause_uses_reset_header(clock: FakeClock) -> None:
    rules = (
        RateHeaderRule(
            header="x-ratelimit-remaining", meaning="remaining", action="pause_provider", threshold=0
        ),
        RateHeaderRule(header="x-ratelimit-reset", meaning="reset", action="pause_provider"),
    )
    inner = ScriptedTransport(
        clock, [(200, [("x-ratelimit-remaining", "0"), ("x-ratelimit-reset", "12")]), 200]
    )
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=0, header_rules=rules))
    gate.send(make_request(doi="10.1234/a"))
    gate.send(make_request(doi="10.1234/b"))
    assert clock.sleeps == [12.0]


def test_remaining_pause_with_epoch_reset(clock: FakeClock) -> None:
    rules = (
        RateHeaderRule(header="x-ratelimit-remaining", meaning="remaining", action="pause_provider"),
        RateHeaderRule(header="x-ratelimit-reset", meaning="reset", action="pause_provider"),
    )
    epoch = str(int(T0.timestamp()) + 20)
    inner = ScriptedTransport(
        clock, [(200, [("x-ratelimit-remaining", "0"), ("x-ratelimit-reset", epoch)]), 200]
    )
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=0, header_rules=rules))
    gate.send(make_request(doi="10.1234/a"))
    gate.send(make_request(doi="10.1234/b"))
    assert clock.sleeps == [20.0]


def test_remaining_pause_without_reset_uses_backoff_base(clock: FakeClock) -> None:
    rules = (RateHeaderRule(header="x-ratelimit-remaining", meaning="remaining", action="pause_provider"),)
    inner = ScriptedTransport(
        clock, [(200, [("x-ratelimit-remaining", "1")]), (200, [("x-ratelimit-remaining", "0")]), 200]
    )
    gate = _gate(clock, inner, RateLimitPolicy(min_interval_ms=0, backoff_base_ms=1500, header_rules=rules))
    gate.send(make_request(doi="10.1234/a"))
    gate.send(make_request(doi="10.1234/b"))
    gate.send(make_request(doi="10.1234/c"))
    assert clock.sleeps == [1.5]


# --------------------------------------------------------------------------- concurrency


class _SlowTransport:
    def __init__(self) -> None:
        self.active = 0
        self.peak = 0
        self.lock = threading.Lock()

    def send(self, request: HttpRequest) -> HttpResponse:
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        time.sleep(0.02)
        with self.lock:
            self.active -= 1
        return HttpResponse(request_fingerprint=request.fingerprint(), status=200, retrieved_at=T0)


@pytest.mark.parametrize("limit", [1, 2])
def test_concurrency_gate_bounds_in_flight_requests(clock: FakeClock, limit: int) -> None:
    inner = _SlowTransport()
    gate = RateLimitedTransport(
        inner,
        GateState("crossref", RateLimitPolicy(min_interval_ms=0, max_concurrency=limit)),
        clock=clock,
        sleeper=clock,
    )
    threads = [threading.Thread(target=gate.send, args=(make_request(doi=f"10.1234/{i}"),)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert inner.peak <= limit
    assert gate.state.in_flight == 0
    assert gate.state.attempts == 6


# --------------------------------------------------------------------------- run budget


def test_run_budget_counts_requests(clock: FakeClock) -> None:
    inner = ScriptedTransport(clock, [200])
    budget = RunBudgetTransport(inner, 2, clock=clock)
    budget.send(make_request(doi="10.1234/a"))
    budget.send(make_request(doi="10.1234/b"))
    with pytest.raises(TransportError) as ei:
        budget.send(make_request(doi="10.1234/c"))
    assert ei.value.reason is UnavailableReason.RUN_BUDGET_EXHAUSTED
    assert ei.value.retrieved_at == T0
    assert (budget.sent, budget.refused, len(inner.calls)) == (2, 1, 2)


def test_run_budget_zero_and_unlimited(clock: FakeClock) -> None:
    inner = ScriptedTransport(clock, [200])
    with pytest.raises(TransportError):
        RunBudgetTransport(inner, 0, clock=clock).send(make_request())
    unlimited = RunBudgetTransport(inner, None, clock=clock)
    for i in range(20):
        unlimited.send(make_request(doi=f"10.1234/{i}"))
    assert unlimited.sent == 20
    with pytest.raises(ValueError):
        RunBudgetTransport(inner, -1, clock=clock)
