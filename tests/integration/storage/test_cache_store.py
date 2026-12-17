"""HTTP response cache rows: cacheability, TTLs, offline staleness, slices, tampering ."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.cache_store import CacheStore, is_cacheable, ttl_for
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.config.models import CacheConfig
from citeproof.errors import IntegrityError
from citeproof.model.enums import UnavailableReason
from citeproof.providers.transport import TransportError, exchange_for_error
from tests.support.factories import T0, make_exchange, make_request, make_response

pytestmark = pytest.mark.integration

BODY = b'{"message":{"DOI":"10.1109/cvpr.2016.90"}}'


@pytest.fixture
def cache(user_conn: sqlite3.Connection, clock: FakeClock) -> CacheStore:
    return CacheStore(user_conn, clock=clock)


def test_ttl_for_categories() -> None:
    cfg = CacheConfig(ttl_days=7, retraction_ttl_days=1, negative_ttl_days=2)
    assert ttl_for(cfg, "metadata") == timedelta(days=7)
    assert ttl_for(cfg, "retraction") == timedelta(days=1)
    assert ttl_for(cfg, "negative") == timedelta(days=2)


def test_put_get_round_trip(cache: CacheStore) -> None:
    req = make_request()
    resp = make_response(req, body=BODY)
    ex = make_exchange(req, resp)
    assert cache.put(ex, BODY, category="metadata", ttl=timedelta(days=7))
    hit = cache.get(req.fingerprint())
    assert hit is not None
    assert hit.exchange == ex and hit.body == BODY and hit.category == "metadata"
    assert hit.stored_at == T0 and hit.expires_at == T0 + timedelta(days=7)
    out = hit.to_response()
    assert out.from_cache is True
    assert out.retrieved_at == resp.retrieved_at  # the original retrieval time
    assert (out.status, out.headers, out.body, out.request_fingerprint) == (
        resp.status,
        resp.headers,
        resp.body,
        req.fingerprint(),
    )
    assert cache.count() == 1 and cache.count("crossref") == 1 and cache.count("openalex") == 0


def test_documented_404_is_cacheable_as_negative(cache: CacheStore) -> None:
    req = make_request()
    ex = make_exchange(
        req, make_response(req, status=404, body=b"Resource not found.", content_type="text/plain")
    )
    assert cache.put(ex, b"Resource not found.", category="negative", ttl=timedelta(days=1))
    hit = cache.lookup(req.fingerprint(), offline=False)
    assert hit is not None and hit.to_response().status == 404


@pytest.mark.parametrize("status", [202, 301, 401, 403, 429, 500, 503])
def test_unavailable_statuses_are_never_cached(cache: CacheStore, status: int) -> None:
    req = make_request()
    ex = make_exchange(req, make_response(req, status=status, body=b"x"))
    assert not is_cacheable(ex)
    assert cache.put(ex, b"x", category="metadata", ttl=timedelta(days=7)) is False
    assert cache.get(req.fingerprint()) is None
    assert cache.count() == 0
    assert cache.evidence.exchange_by_id(ex.exchange_id) is None  # nothing written at all


@pytest.mark.parametrize("reason", [UnavailableReason.TIMEOUT, UnavailableReason.OFFLINE])
def test_transport_errors_are_never_cached(cache: CacheStore, reason: UnavailableReason) -> None:
    ex = exchange_for_error(make_request(), TransportError(reason, retrieved_at=T0))
    assert cache.put(ex, b"", category="metadata", ttl=timedelta(days=7)) is False
    assert cache.count() == 0


def test_online_ttl_and_offline_stale(cache: CacheStore, clock: FakeClock) -> None:
    req = make_request()
    cache.put(
        make_exchange(req, make_response(req, body=BODY)), BODY, category="retraction", ttl=timedelta(days=1)
    )
    fp = req.fingerprint()
    fresh = cache.lookup(fp, offline=False)
    assert fresh is not None and not fresh.stale
    clock.sleep(86400 + 1)
    assert cache.lookup(fp, offline=False) is None  # online: expired entries are ignored
    stale = cache.lookup(fp, offline=True)
    assert stale is not None and stale.stale and stale.body == BODY  # offline: TTL ignored, marked stale
    assert cache.get(fp) is not None  # still stored
    assert cache.purge_expired() == 1
    assert cache.lookup(fp, offline=True) is None


def test_zero_ttl_is_expired_immediately_online(cache: CacheStore) -> None:
    req = make_request()
    cache.put(make_exchange(req, make_response(req, body=BODY)), BODY, category="metadata", ttl=timedelta(0))
    assert cache.lookup(req.fingerprint(), offline=False) is None
    assert cache.lookup(req.fingerprint(), offline=True) is not None


def test_refresh_replaces_entry(cache: CacheStore, clock: FakeClock) -> None:
    req = make_request()
    cache.put(
        make_exchange(req, make_response(req, body=b"old")),
        b"old",
        category="metadata",
        ttl=timedelta(days=1),
    )
    clock.sleep(3600)
    cache.put(
        make_exchange(req, make_response(req, body=b"new")),
        b"new",
        category="metadata",
        ttl=timedelta(days=1),
    )
    hit = cache.get(req.fingerprint())
    assert hit is not None and hit.body == b"new" and hit.stored_at == T0 + timedelta(hours=1)
    assert cache.count() == 1


def test_per_id_slices_of_a_batch(cache: CacheStore) -> None:
    batch_req = make_request(provider="openalex", doi="10.1000/a")
    batch = make_exchange(batch_req, make_response(batch_req, body=b'{"results":[1,2]}'))
    cache.put(batch, b'{"results":[1,2]}', category="metadata", ttl=timedelta(days=7))
    slices = []
    for doi, body in (("10.1000/b", b'{"id":2}'), ("10.1000/c", b'{"id":1}')):
        req = make_request(provider="openalex", doi=doi)
        ex = make_exchange(req, make_response(req, body=body))
        assert cache.put(
            ex, body, category="metadata", ttl=timedelta(days=7), parent_exchange_id=batch.exchange_id
        )
        slices.append(req.fingerprint())
    assert cache.slices_of(batch.exchange_id) == tuple(sorted(slices))
    hit = cache.get(slices[0])
    assert hit is not None and hit.parent_exchange_id == batch.exchange_id
    req = make_request(provider="openalex", doi="10.1000/d")
    with pytest.raises(IntegrityError):
        cache.put(
            make_exchange(req, make_response(req, body=b"{}")),
            b"{}",
            category="metadata",
            ttl=timedelta(days=7),
            parent_exchange_id="9" * 64,
        )
    assert cache.get(req.fingerprint()) is None  # the failed put was rolled back


def test_invalidate_and_clear(cache: CacheStore) -> None:
    fps: list[str] = []
    for provider in ("crossref", "crossref", "datacite"):
        req = make_request(provider=provider, doi=f"10.1000/{len(fps)}")
        cache.put(
            make_exchange(req, make_response(req, body=BODY)),
            BODY,
            category="metadata",
            ttl=timedelta(days=1),
        )
        fps.append(req.fingerprint())
    assert cache.invalidate(fps[0]) and not cache.invalidate(fps[0])
    assert cache.clear("crossref") == 1
    assert cache.count() == 1
    assert cache.clear() == 1
    assert cache.count() == 0
    # clearing the cache keeps the recorded exchanges (snapshots may reference them)
    assert cache.evidence.stats().exchanges == 3


def test_tampered_cache_row(cache: CacheStore) -> None:
    req = make_request()
    cache.put(
        make_exchange(req, make_response(req, body=BODY)), BODY, category="metadata", ttl=timedelta(days=1)
    )
    other = make_request(doi="10.1000/other")
    other_ex = make_exchange(other, make_response(other, body=b"other"))
    cache.evidence.record_exchange(other_ex, b"other")
    cache.conn.execute("UPDATE http_cache SET exchange_id = ?", (other_ex.exchange_id,))
    with pytest.raises(IntegrityError):
        cache.get(req.fingerprint())


def test_tampered_cached_body(cache: CacheStore) -> None:
    req = make_request()
    cache.put(
        make_exchange(req, make_response(req, body=BODY)), BODY, category="metadata", ttl=timedelta(days=1)
    )
    cache.conn.execute("UPDATE blobs SET size = size + 1")
    with pytest.raises(IntegrityError):
        cache.lookup(req.fingerprint(), offline=False)


def test_validation_of_arguments(cache: CacheStore) -> None:
    req = make_request()
    ex = make_exchange(req, make_response(req, body=BODY))
    with pytest.raises(ValueError):
        cache.put(ex, BODY, category="bogus", ttl=timedelta(days=1))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        cache.put(ex, BODY, category="metadata", ttl=timedelta(days=-1))
    with pytest.raises(ValueError):
        CacheStore(cache.conn, evidence=EvidenceStore(open_database(":memory:", USER_STORE_SCHEMA)))


def test_cache_survives_reopen(user_db_path: Path, clock: FakeClock) -> None:
    req = make_request()
    conn = open_database(user_db_path, USER_STORE_SCHEMA)
    CacheStore(conn, clock=clock).put(
        make_exchange(req, make_response(req, body=BODY)), BODY, category="metadata", ttl=timedelta(days=7)
    )
    conn.close()
    conn = open_database(user_db_path, USER_STORE_SCHEMA)
    try:
        hit = CacheStore(conn, clock=clock).lookup(req.fingerprint(), offline=False)
        assert hit is not None and hit.body == BODY
    finally:
        conn.close()
