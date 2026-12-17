"""RetryingTransport over the provider gate: what is retried, waits, caps, final outcome."""

from __future__ import annotations

from datetime import timedelta

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.http.ratelimit import GateState, RateLimitedTransport
from citeproof.adapters.http.retry import RetryingTransport, is_retryable_status
from citeproof.model.enums import UnavailableReason
from citeproof.providers.base import RateLimitPolicy
from citeproof.providers.transport import HttpRequest, TransportError
from tests.support.factories import make_request, make_search_query
from tests.unit.http_transport.conftest import T0, Answer, ScriptedTransport


def _stack(
    clock: FakeClock, answers: list[Answer], **policy: object
) -> tuple[RetryingTransport, RateLimitedTransport, ScriptedTransport]:
    fields: dict[str, object] = {"min_interval_ms": 0, "backoff_base_ms": 1000, "max_retries": 3}
    fields.update(policy)
    state = GateState("crossref", RateLimitPolicy.model_validate(fields))
    inner = ScriptedTransport(clock, answers)
    gate = RateLimitedTransport(inner, state, clock=clock, sleeper=clock)
    return RetryingTransport(gate, state, clock=clock, sleeper=clock), gate, inner


def test_retryable_statuses() -> None:
    assert is_retryable_status(429)
    assert is_retryable_status(500)
    assert is_retryable_status(503)
    for s in (200, 202, 301, 400, 401, 403, 404, 410, 418):
        assert not is_retryable_status(s)


def test_503_then_200_every_attempt_passes_the_gate(clock: FakeClock) -> None:
    retry, gate, inner = _stack(clock, [503, 503, 200])
    resp = retry.send(make_request())
    assert resp.status == 200
    assert resp.attempts == 3
    assert gate.state.attempts == 3 == len(inner.calls)
    assert clock.sleeps == [1.0, 2.0]  # exponential backoff, no jitter


def test_gate_spacing_applies_to_retries(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [500, 200], min_interval_ms=3000, backoff_base_ms=1000)
    assert retry.send(make_request()).status == 200
    # backoff 1 s, then the gate waits the remaining 2 s of the 3 s spacing
    assert [t for _, t in inner.calls] == [0.0, 3.0]
    assert clock.sleeps == [1.0, 2.0]


@pytest.mark.parametrize("status", [200, 202, 301, 400, 401, 403, 404, 410])
def test_non_retryable_statuses_are_returned_at_once(clock: FakeClock, status: int) -> None:
    retry, _, inner = _stack(clock, [status, 200])
    resp = retry.send(make_request())
    assert resp.status == status
    assert resp.attempts == 1
    assert len(inner.calls) == 1
    assert clock.sleeps == []


def test_retry_after_within_cap_is_waited_for(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [(429, [("retry-after", "10")]), 200])
    resp = retry.send(make_request())
    assert (resp.status, resp.attempts) == (200, 2)
    assert inner.calls[1][1] == 10.0
    assert sum(clock.sleeps) == 10.0


def test_retry_after_as_http_date(clock: FakeClock) -> None:
    when = (T0 + timedelta(seconds=8)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    retry, _, inner = _stack(clock, [(429, [("retry-after", when)]), 200])
    assert retry.send(make_request()).status == 200
    assert inner.calls[1][1] == 8.0


def test_retry_after_beyond_cap_returns_the_429(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [(429, [("retry-after", "3600")]), 200], max_retry_after_s=60)
    resp = retry.send(make_request())
    assert (resp.status, resp.attempts) == (429, 1)
    assert resp.header("retry-after") == "3600"
    assert clock.sleeps == []
    assert len(inner.calls) == 1
    # The block covers the whole provider: the next request fails fast, nothing is sent.
    with pytest.raises(TransportError) as ei:
        retry.send(make_request(doi="10.1234/other"))
    assert ei.value.reason is UnavailableReason.RATE_LIMITED
    assert len(inner.calls) == 1


def test_retry_after_ignored_when_not_honoured(clock: FakeClock) -> None:
    retry, _, _ = _stack(clock, [(429, [("retry-after", "3600")]), 200], honour_retry_after=False)
    assert retry.send(make_request()).status == 200
    assert clock.sleeps == [1.0]


def test_exhausted_retries_return_the_last_response(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [500, 502, 503], max_retries=2)
    resp = retry.send(make_request())
    assert (resp.status, resp.attempts) == (503, 3)
    assert len(inner.calls) == 3


def test_backoff_is_capped(clock: FakeClock) -> None:
    retry, _, _ = _stack(clock, [500], max_retries=5, backoff_base_ms=1000, backoff_cap_ms=3000)
    assert retry.send(make_request()).status == 500
    assert clock.sleeps == [1.0, 2.0, 3.0, 3.0, 3.0]


def test_zero_retries(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [503, 200], max_retries=0)
    assert retry.send(make_request()).status == 503
    assert len(inner.calls) == 1


def test_timeout_is_retried_then_succeeds(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [UnavailableReason.TIMEOUT, UnavailableReason.NETWORK_ERROR, 200])
    resp = retry.send(make_request())
    assert (resp.status, resp.attempts) == (200, 3)
    assert len(inner.calls) == 3


def test_timeouts_surface_as_transport_error_timeout(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [UnavailableReason.TIMEOUT], max_retries=2)
    with pytest.raises(TransportError) as ei:
        retry.send(make_request())
    assert ei.value.reason is UnavailableReason.TIMEOUT
    assert len(inner.calls) == 3


@pytest.mark.parametrize(
    "reason",
    [
        UnavailableReason.OFFLINE,
        UnavailableReason.RUN_BUDGET_EXHAUSTED,
        UnavailableReason.UNEXPECTED_RESPONSE,
    ],
)
def test_other_transport_errors_are_not_retried(clock: FakeClock, reason: UnavailableReason) -> None:
    retry, _, inner = _stack(clock, [reason, 200])
    with pytest.raises(TransportError) as ei:
        retry.send(make_request())
    assert ei.value.reason is reason
    assert len(inner.calls) == 1
    assert clock.sleeps == []


def test_budget_exhaustion_is_not_retried(clock: FakeClock) -> None:
    from citeproof.providers.base import RateHeaderRule

    rule = RateHeaderRule(header="x-ratelimit-remaining-usd", meaning="remaining", action="budget_exhausted")
    state = GateState("openalex", RateLimitPolicy(min_interval_ms=0, header_rules=(rule,)))
    inner = ScriptedTransport(clock, [(200, [("x-ratelimit-remaining-usd", "0")])])
    gate = RateLimitedTransport(inner, state, clock=clock, sleeper=clock)
    retry = RetryingTransport(gate, state, clock=clock, sleeper=clock)
    assert retry.send(make_request("openalex")).status == 200
    with pytest.raises(TransportError) as ei:
        retry.send(make_request("openalex", doi="10.1234/b"))
    assert ei.value.reason is UnavailableReason.BUDGET_EXHAUSTED
    assert len(inner.calls) == 1


# ---------------------------------------------------------------- repeatedly failing provider
def _search_request(title: str = "Deep Learning") -> HttpRequest:
    return make_request(
        url="https://api.crossref.example.org/works",
        params=(("query", title),),
        queries=(make_search_query("crossref", title=title),),
    )


def test_searches_are_skipped_after_repeated_failures(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [503], max_retries=1)
    for title in ("First Title", "Second Title"):
        assert retry.send(_search_request(title)).status == 503
    sent = len(inner.calls)
    assert sent == 3  # two attempts, then a single attempt after the first failure
    with pytest.raises(TransportError) as err:
        retry.send(_search_request("Third Title"))
    assert err.value.reason is UnavailableReason.SERVER_ERROR
    assert "searches skipped" in str(err.value)
    assert len(inner.calls) == sent  # nothing reached the network


def test_lookups_still_run_when_searches_are_skipped(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [503, 503, 503, 200], max_retries=1)
    for title in ("First Title", "Second Title"):
        retry.send(_search_request(title))
    assert retry.send(make_request()).status == 200
    assert len(inner.calls) == 4


def test_a_success_resets_the_failure_count(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [503, 200, 503, 200], max_retries=0)
    assert retry.send(make_request(doi="10.1000/a")).status == 503
    assert retry.send(make_request(doi="10.1000/b")).status == 200
    assert retry.send(make_request(doi="10.1000/c")).status == 503
    assert retry.send(make_request(doi="10.1000/d")).status == 200
    assert len(inner.calls) == 4


def test_repeated_429_and_timeouts_trip_with_their_reason(clock: FakeClock) -> None:
    retry, _, _ = _stack(clock, [429], max_retries=0)
    retry.send(make_request(doi="10.1000/a"))
    retry.send(make_request(doi="10.1000/b"))
    with pytest.raises(TransportError) as err:
        retry.send(make_request(doi="10.1000/c"))
    assert err.value.reason is UnavailableReason.RATE_LIMITED

    retry, _, _ = _stack(clock, [UnavailableReason.TIMEOUT], max_retries=0)
    for doi in ("10.1000/a", "10.1000/b"):
        with pytest.raises(TransportError):
            retry.send(make_request(doi=doi))
    with pytest.raises(TransportError) as err:
        retry.send(make_request(doi="10.1000/c"))
    assert err.value.reason is UnavailableReason.TIMEOUT
    assert "lookups skipped" in str(err.value)


def test_non_retryable_failures_do_not_trip(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [404], max_retries=0)
    for doi in ("10.1000/a", "10.1000/b", "10.1000/c"):
        assert retry.send(make_request(doi=doi)).status == 404
    assert len(inner.calls) == 3


def test_after_a_failure_the_next_request_is_tried_once(clock: FakeClock) -> None:
    retry, _, inner = _stack(clock, [503, 503, 503, 200, 503, 200], max_retries=2)
    assert retry.send(make_request(doi="10.1000/a")).status == 503  # three attempts
    assert retry.send(make_request(doi="10.1000/b")).status == 200  # one attempt, resets
    assert len(inner.calls) == 4
    resp = retry.send(make_request(doi="10.1000/c"))  # full retries again
    assert resp.status == 200
    assert resp.attempts == 2
