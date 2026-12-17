"""FR-042: doi.org/ra reuses the per-DOI slices of earlier batch answers.

Each batch answer is also stored as one singleton slice per DOI. When a later chunk holds
DOIs with a stored slice, those DOIs are asked for alone (answered from storage) and only the
others go out as one batch, so adding a reference to a bibliography re-requests only the new
DOI.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.model.enums import Outcome, RunMode, UnavailableReason
from citeproof.pipeline.wiring import RunWiring, build_wiring
from citeproof.providers.base import ProviderContext, RaResult
from citeproof.providers.doi_ra import DoiRaResolver
from citeproof.providers.transport import FixtureTransport, HttpRequest, HttpResponse

T0 = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
CTX = ProviderContext(tool_version="0.1.0")
A, B, C = "10.1038/nature14539", "10.1109/cvpr.2016.90", "10.5555/new.reference"


class SetProbe:
    """A probe that knows which request fingerprints are stored."""

    def __init__(self, resolver: DoiRaResolver, stored: tuple[tuple[str, ...], ...]) -> None:
        self.stored = {resolver.build_request(chunk).fingerprint() for chunk in stored}

    def has_response(self, request: HttpRequest) -> bool:
        return request.fingerprint() in self.stored


def _plan(stored: tuple[tuple[str, ...], ...], chunk: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    plain = DoiRaResolver(FixtureTransport({}), CTX)
    return DoiRaResolver(FixtureTransport({}), CTX, probe=SetProbe(plain, stored)).plan_chunk(chunk)


# --------------------------------------------------------------------------- plan_chunk


def test_without_a_probe_the_chunk_is_one_batch() -> None:
    assert DoiRaResolver(FixtureTransport({}), CTX).plan_chunk((A, B, C)) == ((A, B, C),)


@pytest.mark.parametrize(
    ("stored", "chunk", "expected"),
    [
        ((), (A, B, C), ((A, B, C),)),  # nothing stored
        (((A, B, C),), (A, B, C), ((A, B, C),)),  # the whole batch is stored
        (((A,), (B,)), (A, B, C), ((A,), (B,), (C,))),  # only the new DOI goes out
        (((B,),), (A, B, C), ((B,), (A, C))),  # singletons first, then the rest as one batch
        (((A,), (B,), (C,)), (A, B, C), ((A,), (B,), (C,))),  # every slice stored: no batch
        (((A,),), (A,), ((A,),)),  # a one-DOI chunk is its own singleton
        (((A, B),), (A, B, C), ((A, B, C),)),  # another batch is not a slice
    ],
    ids=["none", "whole-batch", "new-doi", "mixed", "all-slices", "single", "other-batch"],
)
def test_stored_slices_split_the_chunk(
    stored: tuple[tuple[str, ...], ...], chunk: tuple[str, ...], expected: tuple[tuple[str, ...], ...]
) -> None:
    assert _plan(stored, chunk) == expected


# --------------------------------------------------------------------------- through the stack


class RaNetwork:
    """doi.org/ra stand-in: answers every DOI of a request with the Crossref agency."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, ...]] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        dois = tuple(q.identifier.value for q in request.queries if q.identifier is not None)
        self.asked.append(dois)
        body = json.dumps([{"DOI": d, "RA": "Crossref"} for d in dois]).encode()
        return HttpResponse(
            request_fingerprint=request.fingerprint(),
            status=200,
            headers=(("content-type", "application/json;charset=UTF-8"),),
            body=body,
            retrieved_at=T0,
        )


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    c = open_database(":memory:", USER_STORE_SCHEMA)
    try:
        yield c
    finally:
        c.close()


def _wire(conn: sqlite3.Connection, mode: RunMode, network: RaNetwork | None = None) -> RunWiring:
    clock = FakeClock(T0)
    return build_wiring(
        CiteProofConfig(),
        RunOptions(command="verify", mode=mode),
        clock=clock,
        sleeper=clock,
        user_conn=conn,
        network=network,
    )


def _resolve(w: RunWiring, dois: tuple[str, ...]) -> dict[str, RaResult]:
    assert w.providers.ra is not None
    results, _ = w.providers.ra.resolve(dois)
    return {r.doi: r for r in results}


def test_adding_a_doi_requests_only_the_new_doi(conn: sqlite3.Connection) -> None:
    network = RaNetwork()
    first = _wire(conn, RunMode.ONLINE, network)
    try:
        before = _resolve(first, (A, B))
    finally:
        first.close()
    assert network.asked == [(A, B)]

    second = _wire(conn, RunMode.ONLINE, network)
    try:
        after = _resolve(second, (A, B, C))
    finally:
        second.close()
    assert network.asked == [(A, B), (C,)]  # A and B came from their stored slices
    assert {d: (r.outcome, r.agency) for d, r in after.items()} == {
        A: (Outcome.FOUND, "Crossref"),
        B: (Outcome.FOUND, "Crossref"),
        C: (Outcome.FOUND, "Crossref"),
    }
    for d in (A, B):
        assert (after[d].outcome, after[d].agency) == (before[d].outcome, before[d].agency)


def test_offline_answers_stored_slices_and_reports_the_rest_unavailable(conn: sqlite3.Connection) -> None:
    online = _wire(conn, RunMode.ONLINE, RaNetwork())
    try:
        _resolve(online, (A, B))
    finally:
        online.close()
    offline = _wire(conn, RunMode.OFFLINE)
    try:
        got = _resolve(offline, (A, B, C))
    finally:
        offline.close()
    assert (got[A].outcome, got[A].agency) == (Outcome.FOUND, "Crossref")
    assert (got[B].outcome, got[B].agency) == (Outcome.FOUND, "Crossref")
    assert got[C].outcome is Outcome.UNAVAILABLE
    assert got[C].unavailable_reason is UnavailableReason.OFFLINE


def test_a_repeated_identical_batch_is_answered_whole_from_the_cache(conn: sqlite3.Connection) -> None:
    network = RaNetwork()
    for _ in range(2):
        w = _wire(conn, RunMode.ONLINE, network)
        try:
            _resolve(w, (A, B))
        finally:
            w.close()
    assert network.asked == [(A, B)]
