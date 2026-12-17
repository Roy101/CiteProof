"""Per-provider daily request counts (``provider_daily_requests``), behind
``RateLimitPolicy.daily_request_budget``.

A provider that declares a daily request budget may receive at most that many network
requests per UTC day, across runs. :class:`DailyUsageStore` keeps the count in the user store
so the budget holds over several runs of one day; :meth:`DailyUsageStore.try_consume` checks
and increments it in one ``BEGIN IMMEDIATE`` transaction, so two processes sharing the store
cannot both take the last request. The day is passed in (``YYYY-MM-DD``, from the injected
clock); nothing here reads a clock.

The same store remembers a provider budget seen spent (``provider_budget_spent``, per provider,
scope and UTC day), so a later run of the same day does not send the paid requests the registry
would refuse (:class:`~citeproof.adapters.http.ratelimit.BudgetLedger`).
"""

from __future__ import annotations

import sqlite3

from citeproof.adapters.storage.sqlite import storage_errors, write_transaction

__all__ = ["DailyUsageStore"]


class DailyUsageStore:
    """Daily request counts per provider in the user store."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def used(self, provider: str, day: str) -> int:
        """Requests counted for ``provider`` on ``day``."""
        with storage_errors("read daily request count"):
            row = self.conn.execute(
                "SELECT requests FROM provider_daily_requests WHERE provider = ? AND day = ?",
                (provider, day),
            ).fetchone()
        return int(row[0]) if row is not None else 0

    def try_consume(self, provider: str, day: str, budget: int) -> bool:
        """Count one request for ``provider`` on ``day`` if fewer than ``budget`` were counted;
        False (nothing counted) when the budget is used up."""
        if budget < 0:
            raise ValueError("budget must be >= 0")
        with write_transaction(self.conn), storage_errors("count daily request"):
            row = self.conn.execute(
                "SELECT requests FROM provider_daily_requests WHERE provider = ? AND day = ?",
                (provider, day),
            ).fetchone()
            used = int(row[0]) if row is not None else 0
            if used >= budget:
                return False
            self.conn.execute(
                "INSERT INTO provider_daily_requests(provider, day, requests) VALUES (?, ?, 1) "
                "ON CONFLICT(provider, day) DO UPDATE SET requests = requests + 1",
                (provider, day),
            )
        return True

    def budget_spent(self, provider: str, scope: str, day: str) -> bool:
        """True when the budget of ``provider`` for ``scope`` was recorded as spent on ``day``."""
        with storage_errors("read spent provider budget"):
            row = self.conn.execute(
                "SELECT 1 FROM provider_budget_spent WHERE provider = ? AND scope = ? AND day = ?",
                (provider, scope, day),
            ).fetchone()
        return row is not None

    def mark_budget_spent(self, provider: str, scope: str, day: str) -> None:
        """Record that the budget of ``provider`` for ``scope`` is spent on ``day``."""
        with write_transaction(self.conn), storage_errors("record spent provider budget"):
            self.conn.execute(
                "INSERT OR IGNORE INTO provider_budget_spent(provider, scope, day) VALUES (?, ?, ?)",
                (provider, scope, day),
            )
