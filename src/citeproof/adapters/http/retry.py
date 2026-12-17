"""RetryingTransport: tenacity exponential backoff with cap on 429/5xx/timeouts, honours
Retry-After; final failure surfaces as the last response or TransportError.

It sits *outside* :class:`~citeproof.adapters.http.ratelimit.RateLimitedTransport`
(``Retrying(RateLimited(Httpx))``), so every attempt passes the provider gate, and it
shares that gate's :class:`~citeproof.adapters.http.ratelimit.GateState` policy.

Retried (at most ``RateLimitPolicy.max_retries`` extra attempts):

* HTTP 429 and 5xx responses, unless their ``Retry-After`` exceeds ``max_retry_after_s``:
  then the response is returned at once (it maps to ``UNAVAILABLE(rate_limited)`` /
  ``UNAVAILABLE(server_error)``; a run never sleeps for hours);
* ``TransportError(TIMEOUT)`` and ``TransportError(NETWORK_ERROR)``.

Never retried: any other status (2xx, 3xx, and every 4xx other than 429) and every other
``TransportError`` (gate fail-fast ``RATE_LIMITED``, ``BUDGET_EXHAUSTED``, ``OFFLINE``,
``RUN_BUDGET_EXHAUSTED``, ...).

The wait before attempt ``n + 1`` is ``max(min(backoff_base_ms * 2**(n-1), backoff_cap_ms),
Retry-After)``, without jitter (sleeps never affect results, and determinism keeps the
tests exact). After the last attempt the last response is returned (with ``attempts`` set
to the number of attempts made) or the last ``TransportError`` is raised.

A provider that keeps failing is not waited for again and again: once
:data:`TRIP_AFTER_FAILED_REQUESTS` requests of one kind in a row have ended in a retryable
failure (429, 5xx, timeout or network error) after all their attempts, every later request of
that provider and kind in the run fails at once with ``TransportError`` and the reason of the
last failure, without touching the network. The two kinds are searches (list requests, see
:func:`~citeproof.adapters.http.ratelimit.is_list_request`) and identifier lookups, so a
registry whose search service is paused still answers DOI lookups. While the last request of a
kind failed that way, the next one of that kind is tried once, without retries. A run against a registry
that is down therefore costs a few minutes at most instead of minutes per reference; the
affected lookups are ``unavailable`` (never ``not_found``) and are recorded in the snapshot like
any other failed exchange.

A 429 that spent the provider budget (``GateState.budget_spent_for``, see
:mod:`citeproof.adapters.http.ratelimit`) is neither retried nor counted as a failure: the
registry refuses only the paid requests until its budget resets, and the gate already stops them.
"""

from __future__ import annotations

from typing import Final

import tenacity

from citeproof.adapters.clock import Clock, Sleeper
from citeproof.adapters.http.ratelimit import GateState, is_list_request, parse_retry_after, utc_day
from citeproof.model.enums import UnavailableReason
from citeproof.providers.transport import HttpRequest, HttpResponse, Transport, TransportError

__all__ = [
    "RETRYABLE_TRANSPORT_REASONS",
    "TRIP_AFTER_FAILED_REQUESTS",
    "RetryingTransport",
    "is_retryable_status",
]

#: Requests in a row that failed after all their retries before a provider is skipped for the
#: rest of the run.
TRIP_AFTER_FAILED_REQUESTS: Final = 2

#: Transport failures worth another attempt.
RETRYABLE_TRANSPORT_REASONS: frozenset[UnavailableReason] = frozenset(
    {UnavailableReason.TIMEOUT, UnavailableReason.NETWORK_ERROR}
)


def is_retryable_status(status: int) -> bool:
    """429 and 5xx only; 4xx other than 429 is never retried."""
    return status == 429 or status >= 500


class RetryingTransport:
    """tenacity-driven retry around the provider gate (clock and sleeper injected)."""

    def __init__(self, inner: Transport, state: GateState, *, clock: Clock, sleeper: Sleeper) -> None:
        self._inner = inner
        self.state = state
        self._clock = clock
        self._sleeper = sleeper

    def send(self, request: HttpRequest) -> HttpResponse:
        kind = is_list_request(request)
        with self.state.cond:
            tripped = self.state.tripped.get(kind)
        if tripped is not None:
            what = "searches" if kind else "lookups"
            raise TransportError(
                tripped,
                f"{self.state.provider}: {what} skipped, {TRIP_AFTER_FAILED_REQUESTS} in a row "
                "failed in this run",
                retrieved_at=self._clock.now(),
            )
        with self.state.cond:
            degraded = self.state.failed_requests.get(kind, 0) > 0
        try:
            response = self._send(request, kind, retries=0 if degraded else self.state.policy.max_retries)
        except TransportError as exc:
            self._record(kind, exc.reason if exc.reason in RETRYABLE_TRANSPORT_REASONS else None)
            raise
        if response.status == 429 and self._budget_spent(kind):
            self._record(kind, None)
        elif is_retryable_status(response.status):
            failed = (
                UnavailableReason.RATE_LIMITED if response.status == 429 else UnavailableReason.SERVER_ERROR
            )
            self._record(kind, failed)
        else:
            self._record(kind, None)
        return response

    def _record(self, kind: bool, failure: UnavailableReason | None) -> None:
        """Count consecutive failed requests of one kind; trip that kind after too many."""
        with self.state.cond:
            if failure is None:
                self.state.failed_requests[kind] = 0
                return
            count = self.state.failed_requests.get(kind, 0) + 1
            self.state.failed_requests[kind] = count
            if count >= TRIP_AFTER_FAILED_REQUESTS:
                self.state.tripped[kind] = failure

    def _budget_spent(self, kind: bool) -> bool:
        with self.state.cond:
            return self.state.budget_spent_for(kind, utc_day(self._clock.now()))

    def _send(self, request: HttpRequest, kind: bool, *, retries: int) -> HttpResponse:
        attempts = 0

        def attempt() -> HttpResponse:
            nonlocal attempts
            attempts += 1
            return self._inner.send(request)

        def last_outcome(state: tenacity.RetryCallState) -> HttpResponse:
            assert state.outcome is not None
            result: HttpResponse = state.outcome.result()  # re-raises the last TransportError
            return result

        retrying = tenacity.Retrying(
            stop=tenacity.stop_after_attempt(retries + 1),
            wait=self._wait,
            retry=(
                tenacity.retry_if_exception(self._retry_error)
                | tenacity.retry_if_result(lambda r: self._retry_response(r, kind))
            ),
            sleep=self._sleeper.sleep,
            retry_error_callback=last_outcome,
            reraise=True,
        )
        response: HttpResponse = retrying(attempt)
        if response.attempts != attempts:
            response = response.model_copy(update={"attempts": attempts})
        return response

    # ------------------------------------------------------------------ policy

    def _retry_after(self, response: HttpResponse) -> float | None:
        if not self.state.policy.honour_retry_after:
            return None
        return parse_retry_after(response.header("retry-after"), self._clock.now())

    def _retry_response(self, response: HttpResponse, kind: bool) -> bool:
        if not is_retryable_status(response.status):
            return False
        if response.status == 429 and self._budget_spent(kind):
            return False
        ra = self._retry_after(response)
        return ra is None or ra <= self.state.policy.max_retry_after_s

    @staticmethod
    def _retry_error(error: BaseException) -> bool:
        return isinstance(error, TransportError) and error.reason in RETRYABLE_TRANSPORT_REASONS

    def _wait(self, state: tenacity.RetryCallState) -> float:
        policy = self.state.policy
        n = state.attempt_number
        backoff: float = (
            min(float(policy.backoff_base_ms) * 2.0 ** (n - 1), float(policy.backoff_cap_ms)) / 1000.0
        )
        outcome = state.outcome
        if outcome is not None and not outcome.failed:
            ra = self._retry_after(outcome.result())
            if ra is not None:
                return max(backoff, ra)
        return backoff
