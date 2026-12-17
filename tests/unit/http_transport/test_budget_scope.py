"""A provider budget that pays only for list requests (``RateLimitPolicy.budget_scope="list"``).

The scenario is the OpenAlex recording of one development bibliography: with 0.0008 USD of the
keyless daily budget left, a title search (price 0.001 USD) was refused with a 429 whose
``Retry-After`` (50964 s) is the time to the budget reset. The gate used to block the whole
provider for that time, so every later DOI singleton, which OpenAlex answers free of charge at
that budget, failed as ``rate_limited`` without being sent. The headers and the minimised body
below are those of the recorded refusal."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.http.ratelimit import GateState, MemoryDailyUsage, RateLimitedTransport
from citeproof.adapters.http.retry import RetryingTransport
from citeproof.adapters.storage.usage_store import DailyUsageStore
from citeproof.model.enums import UnavailableReason
from citeproof.providers.base import ProviderContext, RateLimitPolicy
from citeproof.providers.openalex import OpenAlexProvider
from citeproof.providers.transport import HttpRequest, TransportError
from tests.support.factories import make_request, make_search_query
from tests.unit.http_transport.conftest import T0, Answer, ScriptedTransport

#: Response headers of a free singleton answered at the end of the budget (recorded).
SINGLETON_AT_END = (
    ("content-type", "application/json"),
    ("x-ratelimit-cost-usd", "0"),
    ("x-ratelimit-limit-usd", "0.1"),
    ("x-ratelimit-remaining-usd", "0.0008"),
    ("x-ratelimit-reset", "53636"),
)
#: Response headers of a paid search answered earlier the same day (recorded).
SEARCH_OK = (
    ("content-type", "application/json"),
    ("x-ratelimit-cost-usd", "0.001"),
    ("x-ratelimit-limit-usd", "0.1"),
    ("x-ratelimit-remaining-usd", "0.0488"),
    ("x-ratelimit-reset", "55022"),
)
#: The recorded refusal of a title search.
BUDGET_429_HEADERS = (
    ("content-type", "application/json"),
    ("retry-after", "50964"),
    ("x-ratelimit-cost-required-usd", "0.001"),
    ("x-ratelimit-limit-usd", "0.1"),
    ("x-ratelimit-remaining-usd", "0.0008"),
    ("x-ratelimit-reset", "50964"),
)
BUDGET_429_BODY = json.dumps(
    {
        "error": "Rate limit exceeded",
        "message": "Insufficient budget. This request has no API key, so it counts against the "
        "free daily budget shared by everyone on your network's IP address, and that budget is "
        "used up ($0.0008 remaining; resets at midnight UTC).",
        "reason": "daily_budget",
        "retryAfter": 50964,
        "costUsd": 0.001,
        "dailyRemainingUsd": 0.0008,
    }
).encode()
BUDGET_429: Answer = (429, BUDGET_429_HEADERS, BUDGET_429_BODY)


def _policy() -> RateLimitPolicy:
    caps = OpenAlexProvider(
        ScriptedTransport(FakeClock(T0), [200]), ProviderContext(tool_version="0")
    ).capabilities()
    return caps.rate_limit.model_copy(update={"min_interval_ms": 0, "search_min_interval_ms": None})


def _singleton(doi: str) -> HttpRequest:
    return make_request("openalex", doi=doi)


def _search(title: str) -> HttpRequest:
    return HttpRequest(
        provider="openalex",
        url="https://api.openalex.org/works",
        params=(("filter", "title.search:" + title),),
        queries=(make_search_query("openalex", title=title),),
    )


def _stack(
    clock: FakeClock, answers: list[Answer], ledger: MemoryDailyUsage | DailyUsageStore | None = None
) -> tuple[RetryingTransport, GateState, ScriptedTransport]:
    inner = ScriptedTransport(clock, answers)
    state = GateState("openalex", _policy())
    gate = RateLimitedTransport(inner, state, clock=clock, sleeper=clock, ledger=ledger)
    return RetryingTransport(gate, state, clock=clock, sleeper=clock), state, inner


def test_budget_refusal_stops_paid_requests_only(clock: FakeClock) -> None:
    stack, state, inner = _stack(clock, [(200, SEARCH_OK), BUDGET_429, (200, SINGLETON_AT_END)])
    assert stack.send(_search("Fast topological clustering")).status == 200
    refused = stack.send(_search("Gotisches Elementarbuch"))
    assert refused.status == 429 and refused.attempts == 1  # not retried
    assert state.budget_exhausted
    assert state.blocked_until < clock.monotonic() + 1  # the provider is NOT blocked
    # free singletons are still sent and answered
    for doi in ("10.1103/physrevb.91.220407", "10.1109/iolts.2007.66"):
        assert stack.send(_singleton(doi)).status == 200
    # paid requests fail fast as budget_exhausted, never as rate_limited
    with pytest.raises(TransportError) as ei:
        stack.send(_search("Measurement of the charged-particle multiplicity inside jets"))
    assert ei.value.reason is UnavailableReason.BUDGET_EXHAUSTED
    assert len(inner.calls) == 4
    assert clock.sleeps == []


def test_known_price_stops_a_search_before_it_is_sent(clock: FakeClock) -> None:
    """After a free answer shows 0.0008 USD left and a search is known to cost 0.001 USD, the
    next search is not sent (no wasted 429)."""
    stack, state, inner = _stack(clock, [(200, SEARCH_OK), (200, SINGLETON_AT_END)])
    stack.send(_search("Fast topological clustering"))
    stack.send(_singleton("10.5334/gjgl.143"))
    assert state.list_cost == 0.001 and state.budget_exhausted
    with pytest.raises(TransportError) as ei:
        stack.send(_search("Gotisches Elementarbuch"))
    assert ei.value.reason is UnavailableReason.BUDGET_EXHAUSTED
    assert stack.send(_singleton("10.4269/ajtmh.1999.61.898")).status == 200
    assert len(inner.calls) == 3


def test_a_free_lookup_price_is_not_learned(clock: FakeClock) -> None:
    stack, state, _ = _stack(clock, [(200, SINGLETON_AT_END)])
    stack.send(_singleton("10.5334/gjgl.143"))
    assert state.list_cost is None and not state.budget_exhausted


def test_budget_comes_back_on_the_next_utc_day(clock: FakeClock) -> None:
    stack, state, inner = _stack(clock, [BUDGET_429, (200, SEARCH_OK)])
    stack.send(_search("Gotisches Elementarbuch"))
    assert state.budget_exhausted
    clock.sleep(timedelta(days=1).total_seconds())
    assert stack.send(_search("Gotisches Elementarbuch")).status == 200
    assert len(inner.calls) == 2


def test_a_later_run_of_the_same_day_does_not_resend(clock: FakeClock, user_conn: sqlite3.Connection) -> None:
    ledger = DailyUsageStore(user_conn)
    first, _, _ = _stack(clock, [BUDGET_429], ledger)
    first.send(_search("Gotisches Elementarbuch"))
    assert ledger.budget_spent("openalex", "list", clock.now().date().isoformat())

    second, _, inner = _stack(clock, [(200, SINGLETON_AT_END)], DailyUsageStore(user_conn))
    with pytest.raises(TransportError) as ei:
        second.send(_search("Fast topological clustering"))
    assert ei.value.reason is UnavailableReason.BUDGET_EXHAUSTED
    assert second.send(_singleton("10.5334/gjgl.143")).status == 200
    assert len(inner.calls) == 1  # only the free singleton went out

    clock.sleep(timedelta(days=1).total_seconds())
    third, _, inner = _stack(clock, [(200, SEARCH_OK)], DailyUsageStore(user_conn))
    assert third.send(_search("Fast topological clustering")).status == 200


def test_budget_refusal_with_a_short_retry_after_is_not_retried(clock: FakeClock) -> None:
    near_midnight = tuple(
        (k, "30" if k in ("retry-after", "x-ratelimit-reset") else v) for k, v in BUDGET_429_HEADERS
    )
    stack, _, inner = _stack(clock, [(429, near_midnight, BUDGET_429_BODY), (200, SEARCH_OK)])
    assert stack.send(_search("Gotisches Elementarbuch")).status == 429
    assert len(inner.calls) == 1 and clock.sleeps == []


def test_whole_provider_budget_still_blocks_everything(clock: FakeClock) -> None:
    """``budget_scope="all"`` (the default) keeps the earlier behaviour."""
    policy = _policy().model_copy(update={"budget_scope": "all"})
    inner = ScriptedTransport(clock, [BUDGET_429, 200])
    state = GateState("openalex", policy)
    gate = RateLimitedTransport(inner, state, clock=clock, sleeper=clock)
    assert gate.send(_search("Gotisches Elementarbuch")).status == 429
    with pytest.raises(TransportError) as ei:
        gate.send(_singleton("10.5334/gjgl.143"))
    assert ei.value.reason is UnavailableReason.BUDGET_EXHAUSTED
    assert len(inner.calls) == 1
