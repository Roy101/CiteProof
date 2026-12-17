"""Clock and sleeper ports (the only wall-clock access in CiteProof).

Wall-clock time is used for exactly three things: VOLATILE timestamps (``retrieved_at``,
``started_at``), the DEFAULT of a run's ``as_of_date`` (``--as-of`` overrides it; replay
takes it from the snapshot), and pacing/retry sleeps. Retry and rate-limit transports take
a :class:`Clock` and a :class:`Sleeper` so tests run them against :class:`FakeClock`.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Protocol

__all__ = ["Clock", "FakeClock", "Sleeper", "SystemClock", "today_utc"]


class Clock(Protocol):
    def now(self) -> datetime: ...

    def monotonic(self) -> float: ...


class Sleeper(Protocol):
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(max(seconds, 0.0))


class FakeClock:
    """Deterministic clock and sleeper for tests: ``sleep`` advances time instantly."""

    def __init__(self, start: datetime) -> None:
        self._now = start
        self._mono = 0.0
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono

    def sleep(self, seconds: float) -> None:
        s = max(seconds, 0.0)
        self.sleeps.append(s)
        self._mono += s
        self._now += timedelta(seconds=s)


def today_utc(clock: Clock) -> str:
    """Default ``as_of_date``: the UTC date at run start, ISO format."""
    return clock.now().astimezone(UTC).date().isoformat()
