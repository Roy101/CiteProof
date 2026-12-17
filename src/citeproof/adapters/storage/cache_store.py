"""HTTP response cache table (fingerprint, provider, status, headers, blob sha, stored_at,
expires_at).

:class:`CacheStore` is the persistence behind ``adapters.http.cache.CachingTransport``
(ARCHITECTURE.md sections 9 and 21, FR-037/FR-042). One ``http_cache`` row per request
fingerprint points at a stored :class:`~citeproof.model.snapshot.Exchange` (status,
allow-listed headers, body blob) in the same user store, so a cache hit can be turned back
into the exact ``HttpResponse`` (``from_cache=True``, original ``retrieved_at``).

* **What is cached.** Only responses: never a transport error, and never a status that
  always means UNAVAILABLE (202, 3xx, 401, 403, 429, 5xx). :meth:`CacheStore.put` refuses
  those and returns ``False``. Whether a 2xx/404 response is cacheable at all (e.g. an
  anti-bot page with status 200) is decided by the caller.
* **TTL categories.** ``metadata`` (``ttl_days``), ``retraction`` (``retraction_ttl_days``)
  and ``negative`` (``negative_ttl_days``); :func:`ttl_for` maps a :class:`CacheConfig`.
* **Online vs offline.** :meth:`CacheStore.lookup` ignores expired rows online; offline it
  returns them with ``stale=True`` (results must not depend on the wall clock).
* **Per-id slices** of batch answers are rows whose ``parent_exchange_id`` names the batch
  exchange; their own exchange carries the synthetic per-id fingerprint.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

from citeproof.adapters.clock import Clock, SystemClock
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import format_ts, parse_ts, storage_errors, write_transaction
from citeproof.config.models import CacheConfig
from citeproof.errors import IntegrityError
from citeproof.model.snapshot import Exchange
from citeproof.providers.transport import HttpResponse

__all__ = ["CACHE_CATEGORIES", "CacheCategory", "CacheHit", "CacheStore", "is_cacheable", "ttl_for"]

CacheCategory = Literal["metadata", "retraction", "negative"]
CACHE_CATEGORIES: tuple[CacheCategory, ...] = ("metadata", "negative", "retraction")


def ttl_for(config: CacheConfig, category: CacheCategory) -> timedelta:
    days = {
        "metadata": config.ttl_days,
        "retraction": config.retraction_ttl_days,
        "negative": config.negative_ttl_days,
    }[category]
    return timedelta(days=days)


def is_cacheable(exchange: Exchange) -> bool:
    """False for transport errors and for statuses that always mean UNAVAILABLE."""
    s = exchange.status
    if s is None or exchange.transport_error is not None:
        return False
    return not (s in (202, 401, 403, 429) or 300 <= s < 400 or s >= 500)


@dataclass(frozen=True)
class CacheHit:
    fingerprint: str
    provider: str
    exchange: Exchange
    body: bytes
    category: CacheCategory
    stored_at: datetime
    expires_at: datetime
    parent_exchange_id: str | None
    stale: bool = False

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at

    def to_response(self) -> HttpResponse:
        """The response as first received, marked ``from_cache`` (original ``retrieved_at``)."""
        ex = self.exchange
        assert ex.status is not None  # only responses are cached
        return HttpResponse(
            request_fingerprint=self.fingerprint,
            status=ex.status,
            headers=ex.response_headers,
            body=self.body,
            retrieved_at=ex.retrieved_at,
            elapsed_ms=ex.elapsed_ms,
            attempts=max(ex.attempts, 1),
            from_cache=True,
        )


class CacheStore:
    """``http_cache`` rows over the exchanges and blobs of an :class:`EvidenceStore`."""

    def __init__(
        self, conn: sqlite3.Connection, *, clock: Clock | None = None, evidence: EvidenceStore | None = None
    ) -> None:
        self.conn = conn
        self._clock: Clock = clock if clock is not None else SystemClock()
        self.evidence = evidence if evidence is not None else EvidenceStore(conn, clock=self._clock)
        if self.evidence.conn is not conn:
            raise ValueError("the cache and its evidence store must share one connection")

    def put(
        self,
        exchange: Exchange,
        body: bytes,
        *,
        category: CacheCategory,
        ttl: timedelta,
        parent_exchange_id: str | None = None,
    ) -> bool:
        """Cache ``exchange`` (+ body) under its request fingerprint; replaces an older entry.

        Returns False (and stores nothing) for non-cacheable exchanges.
        """
        if category not in CACHE_CATEGORIES:
            raise ValueError(f"unknown cache category {category!r}")
        if ttl < timedelta(0):
            raise ValueError("ttl must be >= 0")
        if not is_cacheable(exchange):
            return False
        now = self._clock.now()
        with write_transaction(self.conn), storage_errors("store cache entry"):
            self.evidence.record_exchange(exchange, body)
            if parent_exchange_id is not None and self.evidence.exchange_by_id(parent_exchange_id) is None:
                raise IntegrityError(f"cache slice names unknown parent exchange {parent_exchange_id}")
            self.conn.execute(
                "INSERT OR REPLACE INTO http_cache(fingerprint, provider, exchange_id, category, stored_at, "
                "expires_at, parent_exchange_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    exchange.request_fingerprint,
                    exchange.provider,
                    exchange.exchange_id,
                    category,
                    format_ts(now),
                    format_ts(now + ttl),
                    parent_exchange_id,
                ),
            )
        return True

    def get(self, fingerprint: str) -> CacheHit | None:
        """The cached entry regardless of expiry (verified; tampering is an IntegrityError)."""
        with storage_errors("read cache entry"):
            row = self.conn.execute(
                "SELECT provider, exchange_id, category, stored_at, expires_at, parent_exchange_id "
                "FROM http_cache WHERE fingerprint = ?",
                (fingerprint,),
            ).fetchone()
        if row is None:
            return None
        provider, exchange_id, category, stored_at, expires_at, parent = row
        ex = self.evidence.exchange_by_id(str(exchange_id))
        if ex is None:
            raise IntegrityError(f"cache entry {fingerprint} points at a missing exchange")
        if ex.request_fingerprint != fingerprint or ex.provider != provider or ex.body_sha256 is None:
            raise IntegrityError(f"cache entry {fingerprint} does not match its exchange (tampered)")
        if category not in CACHE_CATEGORIES:
            raise IntegrityError(f"cache entry {fingerprint} has an unknown category")
        cat: CacheCategory = category
        return CacheHit(
            fingerprint=fingerprint,
            provider=str(provider),
            exchange=ex,
            body=self.evidence.blob(ex.body_sha256),
            category=cat,
            stored_at=parse_ts(str(stored_at)),
            expires_at=parse_ts(str(expires_at)),
            parent_exchange_id=None if parent is None else str(parent),
        )

    def lookup(self, fingerprint: str, *, offline: bool) -> CacheHit | None:
        """Online: fresh entries only. Offline: any entry, expired ones with ``stale=True``."""
        hit = self.get(fingerprint)
        if hit is None:
            return None
        expired = hit.is_expired(self._clock.now())
        if not expired:
            return hit
        if not offline:
            return None
        return replace(hit, stale=True)

    def slices_of(self, parent_exchange_id: str) -> tuple[str, ...]:
        """Fingerprints of the per-id slices cached from one batch exchange (sorted)."""
        with storage_errors("read cache slices"):
            rows = self.conn.execute(
                "SELECT fingerprint FROM http_cache WHERE parent_exchange_id = ? ORDER BY fingerprint",
                (parent_exchange_id,),
            ).fetchall()
        return tuple(str(r[0]) for r in rows)

    def invalidate(self, fingerprint: str) -> bool:
        with write_transaction(self.conn), storage_errors("delete cache entry"):
            cur = self.conn.execute("DELETE FROM http_cache WHERE fingerprint = ?", (fingerprint,))
        return bool(cur.rowcount)

    def purge_expired(self) -> int:
        """Drop expired rows (the exchanges stay until ``EvidenceStore.prune``)."""
        with write_transaction(self.conn), storage_errors("purge cache"):
            cur = self.conn.execute(
                "DELETE FROM http_cache WHERE expires_at <= ?", (format_ts(self._clock.now()),)
            )
        return int(cur.rowcount)

    def clear(self, provider: str | None = None) -> int:
        """``cache clear``: drop every cache row (of one provider). Snapshots are untouched."""
        with write_transaction(self.conn), storage_errors("clear cache"):
            if provider is None:
                cur = self.conn.execute("DELETE FROM http_cache")
            else:
                cur = self.conn.execute("DELETE FROM http_cache WHERE provider = ?", (provider,))
        return int(cur.rowcount)

    def count(self, provider: str | None = None) -> int:
        with storage_errors("count cache entries"):
            if provider is None:
                row = self.conn.execute("SELECT count(*) FROM http_cache").fetchone()
            else:
                row = self.conn.execute(
                    "SELECT count(*) FROM http_cache WHERE provider = ?", (provider,)
                ).fetchone()
        return int(row[0])
