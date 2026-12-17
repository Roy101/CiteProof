"""Shared helpers for the HTTP transport tests: a scripted inner transport, clocks, stores."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.cache_store import CacheStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.model.enums import UnavailableReason
from citeproof.providers.transport import HttpRequest, HttpResponse, TransportError

T0 = datetime(2026, 12, 11, 9, 30, tzinfo=UTC)

Answer = (
    int
    | tuple[int, Sequence[tuple[str, str]]]
    | tuple[int, Sequence[tuple[str, str]], bytes]
    | UnavailableReason
)


class ScriptedTransport:
    """Answers each send with the next scripted answer (the last one repeats).

    An answer is a status, ``(status, headers)``, ``(status, headers, body)`` or an
    UnavailableReason (raised as TransportError). ``calls`` records ``(fingerprint,
    monotonic time)`` of every send, so tests can check gate spacing.
    """

    def __init__(self, clock: FakeClock, answers: Sequence[Answer]) -> None:
        assert answers
        self._clock = clock
        self._answers = list(answers)
        self.calls: list[tuple[str, float]] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        self.calls.append((request.fingerprint(), self._clock.monotonic()))
        ans = self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]
        if isinstance(ans, UnavailableReason):
            raise TransportError(ans, retrieved_at=self._clock.now())
        headers: Sequence[tuple[str, str]] = (("content-type", "application/json"),)
        body = b"{}"
        if isinstance(ans, int):
            status = ans
        elif len(ans) == 2:
            status, headers = ans[0], ans[1]
        else:
            status, headers, body = ans[0], ans[1], ans[2]
        return HttpResponse(
            request_fingerprint=request.fingerprint(),
            status=status,
            headers=tuple(sorted((k.lower(), v) for k, v in headers)),
            body=body,
            retrieved_at=self._clock.now(),
        )


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(T0)


@pytest.fixture
def user_conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = open_database(tmp_path / "store.sqlite", USER_STORE_SCHEMA)
    yield conn
    conn.close()


@pytest.fixture
def cache_store(user_conn: sqlite3.Connection, clock: FakeClock) -> CacheStore:
    return CacheStore(user_conn, clock=clock)
