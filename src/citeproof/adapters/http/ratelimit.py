"""Thread-safe per-provider pacing (min interval, separate search interval, concurrency gate,
budget headers) and the deterministic per-run request budget.

* :class:`GateState` is the per-provider state shared by :class:`RateLimitedTransport`
  and :class:`~citeproof.adapters.http.retry.RetryingTransport` (ARCHITECTURE.md
  section 9). A 429 (or a ``Retry-After`` on a 429/503) sets ``blocked_until`` for the
  *whole provider*, not only for the request that saw it.
* :class:`RateLimitedTransport` is the gate every attempt passes (``Retrying`` sits
  outside it). It spaces request starts (``min_interval_ms``; list/search calls also
  respect ``search_min_interval_ms``), bounds in-flight requests (``max_concurrency``),
  waits for ``blocked_until`` and applies :class:`~citeproof.providers.base.RateHeaderRule`
  reactions to response headers. A block longer than ``max_retry_after_s`` is never
  waited for: the request fails fast with ``TransportError(RATE_LIMITED)``; a run never
  sleeps for hours. Once a budget header rule fires (OpenAlex
  ``x-ratelimit-remaining-usd <= 0``, or a remaining budget below the price of the next request)
  every later request the budget covers fails with ``TransportError(BUDGET_EXHAUSTED)`` without
  touching the network, until the UTC day changes.
* **Budget scope** (``RateLimitPolicy.budget_scope``). With ``"list"`` a provider budget pays
  only for list requests (searches and multi-identifier lists, :func:`is_list_request`); single
  lookups are free and keep flowing under the normal pacing after the budget is spent (OpenAlex:
  ``/works/doi:`` and ``/works/W...`` cost nothing). A 429 that is the budget answer (the
  remaining budget is below the request's price, ``cost`` header rules) then marks the budget
  spent and does NOT block the provider: its ``Retry-After`` is the time to the budget reset,
  which concerns only the paid requests. The price is learned from the ``cost`` headers of list
  responses (``x-ratelimit-cost-usd`` on an answer, ``x-ratelimit-cost-required-usd`` on the
  refusal), so a remaining budget below the last price stops paid requests before they are sent.
* A spent budget is kept per provider, scope and UTC day in a :class:`BudgetLedger` (the user
  store's ``provider_budget_spent`` table, or memory for one run), so a second run on the same
  day does not send paid requests the registry would refuse.
* :class:`RunBudgetTransport` enforces ``ProviderConfig.max_requests_per_run``: a request
  COUNT, not wall time. Requests beyond it raise ``TransportError(RUN_BUDGET_EXHAUSTED)``.
  Place it under the recorder and above the cache
  (``Recording(RunBudget(Caching(...)))``) so the count is independent of cache state and
  every refused request is recorded.
* :class:`DailyBudgetTransport` enforces ``RateLimitPolicy.daily_request_budget``: at most
  that many *network* requests (retries included) per provider and UTC day, counted across
  runs in the user store (:class:`~citeproof.adapters.storage.usage_store.DailyUsageStore`)
  or, without a store, in memory for the run (:class:`MemoryDailyUsage`). A request beyond it
  raises ``TransportError(BUDGET_EXHAUSTED)`` without touching the network. Place it under
  the retry layer and over the gate (``Retrying(DailyBudget(RateLimited(network)))``), so
  cache hits never count and every attempt that would reach the network does.

Header rule semantics (the rule combinations this layer can apply; any other combination
is rejected when the transport is built):

=====================  ==================  =================================================
meaning                action              effect
=====================  ==================  =================================================
``remaining``          ``budget_exhausted``  value <= threshold (default 0), or value below the
                                           last ``cost`` of a list request: budget spent for the
                                           rest of the UTC day
``cost``               ``budget_exhausted``  the price of this list request (learned, never a
                                           trigger on its own)
``remaining``          ``pause_provider``  value <= threshold (default 0): block the provider
                                           for the ``reset`` rule's value (seconds, or an
                                           epoch timestamp), else for ``backoff_base_ms``
``reset``              ``pause_provider``  supplies the pause length for the rule above
``limit`` + ``interval``  ``tighten_interval``  spacing >= interval / limit (only tightens)
``concurrency``        ``set_concurrency``  in-flight cap <= value (only tightens, >= 1)
=====================  ==================  =================================================

Clocks and sleeps are injected (:mod:`citeproof.adapters.clock`), so all of this is tested
with :class:`~citeproof.adapters.clock.FakeClock`.
"""

from __future__ import annotations

import math
import re
import threading
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Protocol

from citeproof.adapters.clock import Clock, Sleeper
from citeproof.config.models import ProviderConfig
from citeproof.model.enums import RetrievalMode, UnavailableReason
from citeproof.providers.base import RateHeaderRule, RateLimitPolicy
from citeproof.providers.transport import HttpRequest, HttpResponse, Transport, TransportError

__all__ = [
    "SUPPORTED_HEADER_RULES",
    "BudgetLedger",
    "DailyBudgetTransport",
    "DailyUsage",
    "GateState",
    "MemoryDailyUsage",
    "RateLimitedTransport",
    "RunBudgetTransport",
    "effective_policy",
    "is_list_request",
    "parse_duration_s",
    "parse_retry_after",
    "share_pacing_across_runs",
    "utc_day",
]


class _Pacing:
    """When a provider was last asked, until when it asked to be left alone, and the day its
    budget was seen spent: the part of :class:`GateState` that a server shares across runs."""

    __slots__ = ("blocked_until", "budget_spent_day", "last_list_start", "last_start")

    def __init__(self) -> None:
        self.last_start: float | None = None
        self.last_list_start: float | None = None
        self.blocked_until = -math.inf
        self.budget_spent_day: str | None = None


_shared_pacing: dict[str, _Pacing] | None = None
_shared_lock = threading.Lock()


def share_pacing_across_runs(on: bool = True) -> None:
    """Make every later run of this process share each provider's pacing (minimum interval,
    ``Retry-After`` blocks and a spent budget), so that a server many people use stays one
    polite client of each registry. Off (the default), each run paces itself."""
    global _shared_pacing
    with _shared_lock:
        _shared_pacing = {} if on else None


def _pacing_for(provider: str) -> _Pacing:
    with _shared_lock:
        if _shared_pacing is None:
            return _Pacing()
        return _shared_pacing.setdefault(provider, _Pacing())


#: (meaning, action) pairs this layer implements.
SUPPORTED_HEADER_RULES: frozenset[tuple[str, str]] = frozenset(
    {
        ("remaining", "budget_exhausted"),
        ("cost", "budget_exhausted"),
        ("remaining", "pause_provider"),
        ("reset", "pause_provider"),
        ("limit", "tighten_interval"),
        ("interval", "tighten_interval"),
        ("concurrency", "set_concurrency"),
    }
)

#: A ``reset`` value at or above this is an epoch timestamp, below it a delta in seconds.
_EPOCH_THRESHOLD = 1_000_000_000
_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h)?\s*$", re.IGNORECASE)
_UNIT_S = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_duration_s(value: str) -> float | None:
    """``"1s"`` / ``"60"`` / ``"500ms"`` / ``"2m"`` -> seconds; None if unparseable."""
    m = _DURATION.match(value)
    if m is None:
        return None
    unit = (m.group(2) or "s").lower()
    return float(m.group(1)) * _UNIT_S[unit]


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """``Retry-After`` as seconds from ``now`` (delta-seconds or HTTP-date); None if absent/bad."""
    if value is None:
        return None
    v = value.strip()
    if not v:
        return None
    if v.isdigit():
        return float(int(v))
    try:
        when = parsedate_to_datetime(v)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max((when - now).total_seconds(), 0.0)


def _parse_number(value: str) -> float | None:
    try:
        f = float(value.strip())
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def is_list_request(request: HttpRequest) -> bool:
    """Search calls and batch (multi-id) calls are paced as list calls."""
    return len(request.queries) > 1 or any(q.mode is RetrievalMode.SEARCH for q in request.queries)


def utc_day(when: datetime) -> str:
    """The UTC day (``YYYY-MM-DD``) of an aware timestamp."""
    return when.astimezone(UTC).date().isoformat()


class BudgetLedger(Protocol):
    """Where a spent provider budget is remembered per provider, scope and UTC day."""

    def budget_spent(self, provider: str, scope: str, day: str) -> bool:
        """True when the budget of ``provider`` for ``scope`` was seen spent on ``day``."""
        ...

    def mark_budget_spent(self, provider: str, scope: str, day: str) -> None:
        """Remember that the budget of ``provider`` for ``scope`` is spent on ``day``."""
        ...


def effective_policy(policy: RateLimitPolicy, config: ProviderConfig | None) -> RateLimitPolicy:
    """Apply user configuration, which may only TIGHTEN the built-in pacing."""
    if config is None:
        return policy
    update: dict[str, object] = {}
    if config.min_interval_ms is not None:
        update["min_interval_ms"] = max(policy.min_interval_ms, config.min_interval_ms)
        if policy.search_min_interval_ms is not None:
            update["search_min_interval_ms"] = max(policy.search_min_interval_ms, config.min_interval_ms)
    if config.max_retries is not None:
        update["max_retries"] = min(policy.max_retries, config.max_retries)
    if not update:
        return policy
    return RateLimitPolicy.model_validate({**policy.model_dump(), **update})


class GateState:
    """Per-provider pacing state, shared by the retry layer and the gate (thread-safe).

    Monotonic times come from the injected clock. ``blocked_until`` is ``-inf`` when the
    provider is not blocked.
    """

    def __init__(self, provider: str, policy: RateLimitPolicy) -> None:
        for rule in policy.header_rules:
            if (rule.meaning, rule.action) not in SUPPORTED_HEADER_RULES:
                raise ValueError(
                    f"{provider}: header rule {rule.header!r} ({rule.meaning} -> {rule.action}) "
                    "is not supported by the rate-limit layer"
                )
        self.provider = provider
        self.policy = policy
        self.cond = threading.Condition()
        self.min_interval_s = policy.min_interval_ms / 1000.0
        base_search = policy.search_min_interval_ms
        self.search_min_interval_s = (policy.min_interval_ms if base_search is None else base_search) / 1000.0
        self.max_concurrency = policy.max_concurrency
        self.in_flight = 0
        #: last starts, ``blocked_until`` and the day the budget was seen spent (None: not
        #: spent); shared by the runs of a server (:func:`share_pacing_across_runs`)
        self._pacing = _pacing_for(provider)
        #: The last price of a list request (``cost`` header rules), once one was seen.
        self.list_cost: float | None = None
        self.budget_checked_day: str | None = None
        self.attempts = 0
        # Per request kind (True: search/list request, False: lookup): consecutive requests
        # that failed after all retries, and the reason that kind is skipped for the rest of
        # the run once too many did (see ``adapters.http.retry``).
        self.failed_requests: dict[bool, int] = {}
        self.tripped: dict[bool, UnavailableReason] = {}

    @property
    def last_start(self) -> float | None:
        return self._pacing.last_start

    @last_start.setter
    def last_start(self, value: float | None) -> None:
        self._pacing.last_start = value

    @property
    def last_list_start(self) -> float | None:
        return self._pacing.last_list_start

    @last_list_start.setter
    def last_list_start(self, value: float | None) -> None:
        self._pacing.last_list_start = value

    @property
    def blocked_until(self) -> float:
        return self._pacing.blocked_until

    @blocked_until.setter
    def blocked_until(self, value: float) -> None:
        self._pacing.blocked_until = value

    @property
    def budget_spent_day(self) -> str | None:
        return self._pacing.budget_spent_day

    @budget_spent_day.setter
    def budget_spent_day(self, value: str | None) -> None:
        self._pacing.budget_spent_day = value

    # The methods below must be called with ``cond`` held.

    @property
    def budget_exhausted(self) -> bool:
        """The budget was seen spent in this run (on the day recorded)."""
        return self.budget_spent_day is not None

    def budget_covers(self, list_call: bool) -> bool:
        """Whether a request of this kind is paid from the provider budget."""
        return self.policy.budget_scope == "all" or list_call

    def budget_spent_for(self, list_call: bool, day: str) -> bool:
        """The in-run view: the budget paying for this kind was seen spent on ``day``."""
        return self.budget_covers(list_call) and self.budget_spent_day == day

    def has_budget_rules(self) -> bool:
        return any(r.action == "budget_exhausted" for r in self.policy.header_rules)

    def block_for(self, now_mono: float, seconds: float) -> None:
        self.blocked_until = max(self.blocked_until, now_mono + max(seconds, 0.0))

    def pacing_wait(self, now_mono: float, list_call: bool) -> float:
        wait = 0.0
        if self.last_start is not None:
            wait = max(wait, self.last_start + self.min_interval_s - now_mono)
        if list_call and self.last_list_start is not None:
            wait = max(wait, self.last_list_start + self.search_min_interval_s - now_mono)
        return wait


class RateLimitedTransport:
    """The per-provider gate. Every attempt (retries included) passes it."""

    def __init__(
        self,
        inner: Transport,
        state: GateState,
        *,
        clock: Clock,
        sleeper: Sleeper,
        ledger: BudgetLedger | None = None,
    ) -> None:
        self._inner = inner
        self.state = state
        self._clock = clock
        self._sleeper = sleeper
        self._ledger = ledger

    def send(self, request: HttpRequest) -> HttpResponse:
        if request.provider != self.state.provider:
            raise ValueError(f"gate of {self.state.provider!r} got a {request.provider!r} request")
        list_call = is_list_request(request)
        self._acquire(list_call)
        try:
            response = self._inner.send(request)
        except BaseException:
            self._release(None, list_call)
            raise
        self._release(response, list_call)
        return response

    def budget_blocks(self, list_call: bool) -> bool:
        """Whether the provider budget is spent today for a request of this kind (thread-safe)."""
        st = self.state
        with st.cond:
            return self._budget_blocks(list_call)

    def _budget_blocks(self, list_call: bool) -> bool:
        st = self.state
        if not st.budget_covers(list_call):
            return False
        day = utc_day(self._clock.now())
        if st.budget_spent_day is not None and st.budget_spent_day != day:
            st.budget_spent_day = None  # a new UTC day: the budget was reset
        if (
            st.budget_spent_day is None
            and self._ledger is not None
            and st.has_budget_rules()
            and st.budget_checked_day != day
        ):
            # read the ledger once per day: another run may have spent the budget today
            st.budget_checked_day = day
            if self._ledger.budget_spent(st.provider, st.policy.budget_scope, day):
                st.budget_spent_day = day
        return st.budget_spent_day == day

    def _mark_budget_spent(self) -> None:
        st = self.state
        day = utc_day(self._clock.now())
        if st.budget_spent_day == day:
            return
        st.budget_spent_day = day
        if self._ledger is not None:
            self._ledger.mark_budget_spent(st.provider, st.policy.budget_scope, day)

    # ------------------------------------------------------------------ gate

    def _acquire(self, list_call: bool) -> None:
        st = self.state
        cap = float(st.policy.max_retry_after_s)
        while True:
            with st.cond:
                if self._budget_blocks(list_call):
                    what = "list requests" if st.policy.budget_scope == "list" else "requests"
                    raise TransportError(
                        UnavailableReason.BUDGET_EXHAUSTED,
                        f"{st.provider}: provider budget for {what} spent until the next UTC day",
                        retrieved_at=self._clock.now(),
                    )
                now = self._clock.monotonic()
                blocked = st.blocked_until - now
                if blocked > cap:
                    raise TransportError(
                        UnavailableReason.RATE_LIMITED,
                        f"{st.provider}: blocked for {math.ceil(blocked)} s (above max_retry_after_s)",
                        retrieved_at=self._clock.now(),
                    )
                wait = max(blocked, st.pacing_wait(now, list_call))
                if wait <= 0:
                    if st.in_flight < st.max_concurrency:
                        st.in_flight += 1
                        st.attempts += 1
                        st.last_start = now
                        if list_call:
                            st.last_list_start = now
                        return
                    st.cond.wait()
                    continue
            self._sleeper.sleep(wait)

    def _release(self, response: HttpResponse | None, list_call: bool) -> None:
        st = self.state
        with st.cond:
            st.in_flight -= 1
            if response is not None:
                self._observe(response, list_call)
            st.cond.notify_all()

    def _observe(self, response: HttpResponse, list_call: bool) -> None:
        st = self.state
        policy = st.policy
        now_mono = self._clock.monotonic()
        spent_now = self._apply_budget_rules(response, list_call)
        budget_answer = spent_now and response.status == 429 and policy.budget_scope == "list"
        if (response.status == 429 or response.status == 503) and not budget_answer:
            # the budget answer of a list-scoped budget concerns only the paid requests: its
            # Retry-After (the time to the budget reset) must not stop the free lookups
            ra = parse_retry_after(response.header("retry-after"), self._clock.now())
            if ra is not None and policy.honour_retry_after:
                st.block_for(now_mono, ra)
            elif response.status == 429:
                st.block_for(now_mono, policy.backoff_base_ms / 1000.0)
        self._apply_header_rules(response, now_mono)

    def _apply_budget_rules(self, response: HttpResponse, list_call: bool) -> bool:
        """Learn the list price and decide whether the budget is spent; True when it is."""
        st = self.state
        remaining: float | None = None
        threshold = 0.0
        for rule in st.policy.header_rules:
            if rule.action != "budget_exhausted":
                continue
            raw = response.header(rule.header)
            v = _parse_number(raw) if raw is not None else None
            if v is None:
                continue
            if rule.meaning == "cost":
                # only list requests are priced; a free lookup's price (0) says nothing
                if list_call and v > 0:
                    st.list_cost = v
            elif rule.meaning == "remaining":
                remaining = v
                threshold = float(rule.threshold if rule.threshold is not None else 0)
        if remaining is None:
            return False
        if remaining <= threshold or (st.list_cost is not None and remaining < st.list_cost):
            self._mark_budget_spent()
            return True
        return False

    def _apply_header_rules(self, response: HttpResponse, now_mono: float) -> None:
        st = self.state
        values: dict[tuple[str, str], tuple[RateHeaderRule, str]] = {}
        for rule in st.policy.header_rules:
            raw = response.header(rule.header)
            if raw is not None:
                values[(rule.meaning, rule.action)] = (rule, raw)

        hit = values.get(("remaining", "pause_provider"))
        if hit is not None:
            rule, raw = hit
            v = _parse_number(raw)
            if v is not None and v <= (rule.threshold if rule.threshold is not None else 0):
                st.block_for(now_mono, self._reset_seconds(values))

        limit = values.get(("limit", "tighten_interval"))
        interval = values.get(("interval", "tighten_interval"))
        if limit is not None and interval is not None:
            n = _parse_number(limit[1])
            span = parse_duration_s(interval[1])
            if n is not None and n >= 1 and span is not None:
                spacing = min(span / n, float(st.policy.max_retry_after_s))
                st.min_interval_s = max(st.min_interval_s, spacing)
                st.search_min_interval_s = max(st.search_min_interval_s, st.min_interval_s)

        hit = values.get(("concurrency", "set_concurrency"))
        if hit is not None:
            v = _parse_number(hit[1])
            if v is not None:
                st.max_concurrency = max(1, min(st.max_concurrency, int(v)))

    def _reset_seconds(self, values: dict[tuple[str, str], tuple[RateHeaderRule, str]]) -> float:
        fallback = self.state.policy.backoff_base_ms / 1000.0
        hit = values.get(("reset", "pause_provider"))
        if hit is None:
            return fallback
        v = _parse_number(hit[1])
        if v is None or v < 0:
            return fallback
        if v >= _EPOCH_THRESHOLD:
            return max(v - self._clock.now().timestamp(), 0.0)
        return v


class RunBudgetTransport:
    """Deterministic per-run request COUNT budget (``ProviderConfig.max_requests_per_run``).

    ``None`` means unlimited. Request ``n`` (1-based) is sent iff ``n <= max_requests``;
    later ones raise ``TransportError(RUN_BUDGET_EXHAUSTED)`` (recorded by the recorder
    above). One instance per run and provider stack.
    """

    def __init__(self, inner: Transport, max_requests: int | None, *, clock: Clock) -> None:
        if max_requests is not None and max_requests < 0:
            raise ValueError("max_requests must be >= 0")
        self._inner = inner
        self._max = max_requests
        self._clock = clock
        self._lock = threading.Lock()
        self.sent = 0
        self.refused = 0

    def send(self, request: HttpRequest) -> HttpResponse:
        with self._lock:
            if self._max is not None and self.sent >= self._max:
                self.refused += 1
                raise TransportError(
                    UnavailableReason.RUN_BUDGET_EXHAUSTED,
                    f"{request.provider}: run budget of {self._max} requests reached",
                    retrieved_at=self._clock.now(),
                )
            self.sent += 1
        return self._inner.send(request)


class DailyUsage(BudgetLedger, Protocol):
    """Where daily request counts and spent budgets are kept (the user store, or memory for one
    run)."""

    def try_consume(self, provider: str, day: str, budget: int) -> bool:
        """Count one request unless ``budget`` requests were already counted on ``day``."""
        ...


class MemoryDailyUsage:
    """Daily request counts and spent budgets of one run (no user store): they then hold per
    run."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[tuple[str, str], int] = {}
        self._spent: set[tuple[str, str, str]] = set()

    def budget_spent(self, provider: str, scope: str, day: str) -> bool:
        with self._lock:
            return (provider, scope, day) in self._spent

    def mark_budget_spent(self, provider: str, scope: str, day: str) -> None:
        with self._lock:
            self._spent.add((provider, scope, day))

    def used(self, provider: str, day: str) -> int:
        with self._lock:
            return self._counts.get((provider, day), 0)

    def try_consume(self, provider: str, day: str, budget: int) -> bool:
        if budget < 0:
            raise ValueError("budget must be >= 0")
        with self._lock:
            used = self._counts.get((provider, day), 0)
            if used >= budget:
                return False
            self._counts[(provider, day)] = used + 1
            return True


class DailyBudgetTransport:
    """``RateLimitPolicy.daily_request_budget``: at most ``budget`` network requests per
    provider and UTC day (the day of the injected clock). Beyond it every request raises
    ``TransportError(BUDGET_EXHAUSTED)`` before reaching the network."""

    def __init__(
        self, inner: Transport, provider: str, budget: int, usage: DailyUsage, *, clock: Clock
    ) -> None:
        if budget < 0:
            raise ValueError("budget must be >= 0")
        self._inner = inner
        self._provider = provider
        self._budget = budget
        self._usage = usage
        self._clock = clock
        self.refused = 0

    def send(self, request: HttpRequest) -> HttpResponse:
        now = self._clock.now()
        day = utc_day(now)
        if not self._usage.try_consume(self._provider, day, self._budget):
            self.refused += 1
            raise TransportError(
                UnavailableReason.BUDGET_EXHAUSTED,
                f"{request.provider}: daily request budget of {self._budget} reached",
                retrieved_at=now,
            )
        return self._inner.send(request)
