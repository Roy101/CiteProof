"""``RateLimitPolicy.daily_request_budget``: counters, the transport layer and the run wiring.

A provider that declares a daily request budget gets at most that many network requests per
UTC day. Beyond it a request is ``UNAVAILABLE(budget_exhausted)`` and never reaches the
network; with a user store the count holds across runs of the same day.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.http.ratelimit import DailyBudgetTransport, MemoryDailyUsage
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.adapters.storage.usage_store import DailyUsageStore
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.model.enums import IdentifierType, Outcome, RunMode, UnavailableReason
from citeproof.model.identifiers import Identifier
from citeproof.pipeline import wiring as wiring_module
from citeproof.pipeline.wiring import RunWiring, build_wiring
from citeproof.providers.base import ProviderCapabilities
from citeproof.providers.crossref import CrossrefProvider
from citeproof.providers.transport import HttpRequest, HttpResponse, TransportError
from tests.support.factories import make_request

T0 = datetime(2026, 12, 11, 23, 0, tzinfo=UTC)


class CountingNetwork:
    """Answers every request with Crossref's documented 404 and counts what was sent."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        self.sent.append(request.url)
        return HttpResponse(
            request_fingerprint=request.fingerprint(),
            status=404,
            headers=(("content-type", "text/plain"),),
            body=b"Resource not found.",
            retrieved_at=T0,
        )


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    c = open_database(":memory:", USER_STORE_SCHEMA)
    try:
        yield c
    finally:
        c.close()


# --------------------------------------------------------------------------- counters


def test_memory_usage_counts_per_provider_and_day() -> None:
    usage = MemoryDailyUsage()
    assert [usage.try_consume("crossref", "2026-12-11", 2) for _ in range(3)] == [True, True, False]
    assert usage.used("crossref", "2026-12-11") == 2
    # another day and another provider have their own counts
    assert usage.try_consume("crossref", "2026-12-12", 2)
    assert usage.try_consume("openalex", "2026-12-11", 2)
    assert usage.used("openalex", "2026-12-11") == 1
    assert usage.used("dblp", "2026-12-11") == 0


def test_zero_budget_refuses_everything_and_negative_budget_is_an_error(conn: sqlite3.Connection) -> None:
    assert not MemoryDailyUsage().try_consume("crossref", "2026-12-11", 0)
    assert not DailyUsageStore(conn).try_consume("crossref", "2026-12-11", 0)
    with pytest.raises(ValueError):
        MemoryDailyUsage().try_consume("crossref", "2026-12-11", -1)
    with pytest.raises(ValueError):
        DailyUsageStore(conn).try_consume("crossref", "2026-12-11", -1)


def test_store_usage_counts_and_persists(conn: sqlite3.Connection) -> None:
    store = DailyUsageStore(conn)
    assert store.used("crossref", "2026-12-11") == 0
    assert [store.try_consume("crossref", "2026-12-11", 2) for _ in range(3)] == [True, True, False]
    assert store.used("crossref", "2026-12-11") == 2
    # a second store object over the same database sees the same count
    assert DailyUsageStore(conn).used("crossref", "2026-12-11") == 2
    assert not DailyUsageStore(conn).try_consume("crossref", "2026-12-11", 2)
    assert DailyUsageStore(conn).try_consume("crossref", "2026-12-12", 2)
    # a larger budget (for example after a configuration change) allows more on the same day
    assert store.try_consume("crossref", "2026-12-11", 3)
    assert store.used("crossref", "2026-12-11") == 3


def test_memory_usage_never_exceeds_the_budget_under_concurrency() -> None:
    usage = MemoryDailyUsage()
    granted: list[bool] = []
    lock = threading.Lock()

    def worker() -> None:
        for _ in range(25):
            ok = usage.try_consume("crossref", "2026-12-11", 40)
            with lock:
                granted.append(ok)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert granted.count(True) == 40
    assert usage.used("crossref", "2026-12-11") == 40


# --------------------------------------------------------------------------- transport


def test_transport_refuses_beyond_the_budget_without_reaching_the_network() -> None:
    clock = FakeClock(T0)
    network = CountingNetwork()
    transport = DailyBudgetTransport(network, "crossref", 2, MemoryDailyUsage(), clock=clock)
    for doi in ("10.5555/a", "10.5555/b"):
        assert transport.send(make_request(doi=doi)).status == 404
    with pytest.raises(TransportError) as info:
        transport.send(make_request(doi="10.5555/c"))
    assert info.value.reason is UnavailableReason.BUDGET_EXHAUSTED
    assert info.value.retrieved_at == T0
    assert "daily request budget of 2" in str(info.value)
    assert len(network.sent) == 2
    assert transport.refused == 1


def test_transport_budget_resets_on_the_next_utc_day() -> None:
    clock = FakeClock(T0)  # 23:00 UTC
    network = CountingNetwork()
    usage = MemoryDailyUsage()
    transport = DailyBudgetTransport(network, "crossref", 1, usage, clock=clock)
    transport.send(make_request(doi="10.5555/a"))
    with pytest.raises(TransportError):
        transport.send(make_request(doi="10.5555/b"))
    clock.sleep(timedelta(hours=1).total_seconds())  # 00:00 UTC, the next day
    assert transport.send(make_request(doi="10.5555/b")).status == 404
    assert usage.used("crossref", "2026-12-11") == 1
    assert usage.used("crossref", "2026-12-12") == 1


def test_transport_day_is_the_utc_day_of_an_aware_clock() -> None:
    # 2026-12-12 01:00 at UTC+05:00 is 2026-12-11 20:00 UTC
    local = datetime(2026, 12, 12, 1, 0, tzinfo=timezone(timedelta(hours=5)))
    usage = MemoryDailyUsage()
    DailyBudgetTransport(CountingNetwork(), "crossref", 5, usage, clock=FakeClock(local)).send(make_request())
    assert usage.used("crossref", "2026-12-11") == 1
    assert usage.used("crossref", "2026-12-12") == 0


def test_transport_rejects_a_negative_budget() -> None:
    with pytest.raises(ValueError):
        DailyBudgetTransport(CountingNetwork(), "crossref", -1, MemoryDailyUsage(), clock=FakeClock(T0))


# --------------------------------------------------------------------------- wiring


class BudgetedCrossref(CrossrefProvider):
    """Crossref with a declared daily budget of two requests (built-in policies declare none)."""

    def capabilities(self) -> ProviderCapabilities:
        caps = super().capabilities()
        policy = caps.rate_limit.model_copy(update={"daily_request_budget": 2})
        return caps.model_copy(update={"rate_limit": policy})


@pytest.fixture
def budgeted(monkeypatch: pytest.MonkeyPatch) -> None:
    classes = wiring_module.provider_classes()
    classes["crossref"] = BudgetedCrossref
    monkeypatch.setattr(wiring_module, "provider_classes", lambda plugins=None: dict(classes))


def _wire(network: CountingNetwork, conn: sqlite3.Connection | None, *, no_store: bool = False) -> RunWiring:
    clock = FakeClock(T0)
    return build_wiring(
        CiteProofConfig(),
        RunOptions(command="verify", mode=RunMode.ONLINE, no_store=no_store),
        clock=clock,
        sleeper=clock,
        user_conn=conn,
        network=network,
    )


def _lookup(w: RunWiring, doi: str) -> tuple[Outcome, UnavailableReason | None]:
    result = w.providers.http["crossref"].lookup_by_id(Identifier(type=IdentifierType.DOI, value=doi)).result
    return result.outcome, result.unavailable_reason


def _layers(transport: object) -> list[str]:
    names: list[str] = []
    t: object | None = transport
    while t is not None:
        names.append(type(t).__name__)
        t = getattr(t, "_inner", None)
    return names


@pytest.mark.usefixtures("budgeted")
def test_wiring_enforces_the_declared_budget_within_a_run() -> None:
    network = CountingNetwork()
    w = _wire(network, None)
    try:
        assert DailyBudgetTransport.__name__ in _layers(w.providers.http["crossref"].transport)
        # providers without a declared budget have no budget layer
        assert DailyBudgetTransport.__name__ not in _layers(w.providers.http["openalex"].transport)
        got = [_lookup(w, f"10.5555/budget.{n}") for n in range(3)]
    finally:
        w.close()
    assert got == [
        (Outcome.NOT_FOUND, None),
        (Outcome.NOT_FOUND, None),
        (Outcome.UNAVAILABLE, UnavailableReason.BUDGET_EXHAUSTED),
    ]
    assert len(network.sent) == 2


@pytest.mark.usefixtures("budgeted")
def test_wiring_budget_holds_across_runs_sharing_the_user_store(conn: sqlite3.Connection) -> None:
    network = CountingNetwork()
    first = _wire(network, conn)
    try:
        assert _lookup(first, "10.5555/budget.1") == (Outcome.NOT_FOUND, None)
    finally:
        first.close()
    second = _wire(network, conn)
    try:
        assert _lookup(second, "10.5555/budget.2") == (Outcome.NOT_FOUND, None)
        assert _lookup(second, "10.5555/budget.3") == (
            Outcome.UNAVAILABLE,
            UnavailableReason.BUDGET_EXHAUSTED,
        )
    finally:
        second.close()
    assert len(network.sent) == 2
    assert DailyUsageStore(conn).used("crossref", T0.date().isoformat()) == 2


@pytest.mark.usefixtures("budgeted")
def test_no_store_counts_in_memory_and_leaves_the_user_store_untouched(conn: sqlite3.Connection) -> None:
    network = CountingNetwork()
    for _ in range(2):  # each --no-store run has its own in-memory count
        w = _wire(network, conn, no_store=True)
        try:
            assert _lookup(w, "10.5555/budget.1")[0] is Outcome.NOT_FOUND
        finally:
            w.close()
    assert len(network.sent) == 2
    assert DailyUsageStore(conn).used("crossref", T0.date().isoformat()) == 0
