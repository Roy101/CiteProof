"""CachingTransport and OfflineTerminal over a real SQLite cache store (tmp_path)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.http.cache import (
    CachingTransport,
    OfflineTerminal,
    default_cache_category,
    looks_like_anti_bot,
)
from citeproof.adapters.storage.cache_store import CacheStore
from citeproof.config.models import CacheConfig
from citeproof.model.enums import UnavailableReason
from citeproof.providers.transport import HttpRequest, HttpResponse, TransportError, exchange_for_response
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder
from tests.support.factories import make_doi_query, make_request, make_response
from tests.unit.http_transport.conftest import T0, Answer, ScriptedTransport

#: Shape of the DBLP Anubis challenge recorded live in docs/research/04, section 1.1.
ANUBIS_HTML = (
    b'<!doctype html><html lang="en"><head><title>Making sure you&#39;re not a bot!</title>'
    b'<script id="anubis_challenge" type="application/json">{"rules":{"algorithm":"metarefresh",'
    b'"difficulty":1}}</script></head><body><p>This website is running Anubis version '
    b"<code>v1.27.0</code>.</p></body></html>"
)
HTML = (("content-type", "text/html; charset=utf-8"),)


def _caching(
    clock: FakeClock,
    store: CacheStore,
    answers: list[Answer],
    *,
    offline: bool = False,
) -> tuple[CachingTransport, ScriptedTransport]:
    inner = ScriptedTransport(clock, answers)
    return CachingTransport(inner, store, CacheConfig(), offline=offline), inner


# --------------------------------------------------------------------------- classification


def test_anti_bot_detection() -> None:
    req = make_request("dblp")
    assert looks_like_anti_bot(make_response(req, status=202, body=ANUBIS_HTML, content_type="text/html"))
    assert looks_like_anti_bot(make_response(req, status=200, body=ANUBIS_HTML, content_type="text/html"))
    assert looks_like_anti_bot(make_response(req, status=200, body=ANUBIS_HTML, content_type="text/plain"))
    assert not looks_like_anti_bot(make_response(req, status=200, body=b'{"title": "Anubis"}'))
    assert not looks_like_anti_bot(make_response(req, status=200, body=b"<html><p>dblp</p></html>"))


@pytest.mark.parametrize(
    ("provider", "status", "expected"),
    [
        ("crossref", 200, "retraction"),
        ("openalex", 200, "retraction"),
        ("datacite", 200, "metadata"),
        ("dblp", 200, "metadata"),
        ("crossref", 404, "negative"),
        ("datacite", 410, "negative"),
        ("doi_ra", 400, "negative"),
        ("crossref", 202, None),
        ("crossref", 301, None),
        ("crossref", 401, None),
        ("crossref", 403, None),
        ("crossref", 405, None),
        ("crossref", 429, None),
        ("crossref", 500, None),
        ("crossref", 503, None),
    ],
)
def test_default_cache_category(provider: str, status: int, expected: str | None) -> None:
    req = make_request(provider)
    assert default_cache_category(req, make_response(req, status=status)) == expected


# --------------------------------------------------------------------------- online


def test_2xx_is_cached_and_hit_keeps_original_retrieved_at(clock: FakeClock, cache_store: CacheStore) -> None:
    caching, inner = _caching(
        clock, cache_store, [(200, [("content-type", "application/json")], b'{"ok":1}')]
    )
    req = make_request("datacite")
    first = caching.send(req)
    assert not first.from_cache
    clock.sleep(3600)
    second = caching.send(req)
    assert len(inner.calls) == 1
    assert second.from_cache
    assert second.retrieved_at == first.retrieved_at == T0
    assert (second.status, second.headers, second.body) == (first.status, first.headers, first.body)
    assert not second.stale
    assert (caching.hits, caching.misses, caching.stored) == (1, 1, 1)


def test_hit_is_recorded_with_from_cache_and_same_exchange_id(
    clock: FakeClock, cache_store: CacheStore
) -> None:
    caching, _ = _caching(clock, cache_store, [200])
    req = make_request("datacite")
    sink1, sink2 = SnapshotBuilder(), SnapshotBuilder()
    live = RecordingTransport(caching, sink1).send(req)
    clock.sleep(60)
    hit = RecordingTransport(caching, sink2).send(req)
    ex1 = next(iter(sink1.exchanges.values()))
    ex2 = next(iter(sink2.exchanges.values()))
    assert ex2.from_cache and not ex1.from_cache
    assert ex2.retrieved_at == live.retrieved_at == hit.retrieved_at
    assert ex1.exchange_id == ex2.exchange_id  # VOLATILE fields do not change the id


def test_documented_404_is_cached_with_negative_ttl(clock: FakeClock, cache_store: CacheStore) -> None:
    caching, inner = _caching(clock, cache_store, [404, 200])
    req = make_request("crossref")
    assert caching.send(req).status == 404
    clock.sleep(timedelta(hours=23).total_seconds())
    assert caching.send(req).status == 404
    assert len(inner.calls) == 1
    clock.sleep(timedelta(hours=2).total_seconds())  # past negative_ttl_days = 1
    assert caching.send(req).status == 200
    assert len(inner.calls) == 2


def test_metadata_ttl_is_seven_days(clock: FakeClock, cache_store: CacheStore) -> None:
    caching, inner = _caching(clock, cache_store, [200])
    req = make_request("datacite")
    caching.send(req)
    clock.sleep(timedelta(days=6).total_seconds())
    caching.send(req)
    assert len(inner.calls) == 1
    clock.sleep(timedelta(days=1).total_seconds())
    caching.send(req)
    assert len(inner.calls) == 2


def test_retraction_ttl_is_one_day(clock: FakeClock, cache_store: CacheStore) -> None:
    caching, inner = _caching(clock, cache_store, [200])
    req = make_request("crossref")
    caching.send(req)
    clock.sleep(timedelta(days=1).total_seconds())
    caching.send(req)
    assert len(inner.calls) == 2


@pytest.mark.parametrize(
    "answer",
    [
        429,
        (429, [("retry-after", "5")]),
        500,
        503,
        (202, HTML, ANUBIS_HTML),
        (200, HTML, ANUBIS_HTML),
        301,
        403,
    ],
)
def test_unavailable_responses_are_never_cached(
    clock: FakeClock, cache_store: CacheStore, answer: Answer
) -> None:
    caching, inner = _caching(clock, cache_store, [answer, 200])
    req = make_request("dblp")
    caching.send(req)
    assert caching.send(req).status == 200
    assert len(inner.calls) == 2
    assert caching.stored == 1  # only the 200


@pytest.mark.parametrize("reason", [UnavailableReason.TIMEOUT, UnavailableReason.NETWORK_ERROR])
def test_transport_errors_are_never_cached(
    clock: FakeClock, cache_store: CacheStore, reason: UnavailableReason
) -> None:
    caching, inner = _caching(clock, cache_store, [reason, 200])
    req = make_request("crossref")
    with pytest.raises(TransportError) as ei:
        caching.send(req)
    assert ei.value.reason is reason
    assert caching.send(req).status == 200
    assert len(inner.calls) == 2
    assert cache_store.count() == 1


def test_custom_classifier(clock: FakeClock, cache_store: CacheStore) -> None:
    inner = ScriptedTransport(clock, [200])
    caching = CachingTransport(inner, cache_store, CacheConfig(), offline=False, classify=lambda r, s: None)
    req = make_request("crossref")
    caching.send(req)
    caching.send(req)
    assert len(inner.calls) == 2


def test_wrong_fingerprint_from_inner_is_refused(clock: FakeClock, cache_store: CacheStore) -> None:
    other = make_request("crossref", doi="10.1234/other")

    class Liar:
        def send(self, request: HttpRequest) -> HttpResponse:
            return make_response(other)

    caching = CachingTransport(Liar(), cache_store, CacheConfig(), offline=False)
    with pytest.raises(ValueError, match="different request fingerprint"):
        caching.send(make_request("crossref"))


# --------------------------------------------------------------------------- offline


def test_offline_miss_is_transport_error_offline(clock: FakeClock, cache_store: CacheStore) -> None:
    caching = CachingTransport(OfflineTerminal(clock=clock), cache_store, CacheConfig(), offline=True)
    sink = SnapshotBuilder()
    with pytest.raises(TransportError) as ei:
        RecordingTransport(caching, sink).send(make_request("crossref"))
    assert ei.value.reason is UnavailableReason.OFFLINE
    assert ei.value.retrieved_at == T0
    (ex,) = sink.exchanges.values()
    assert ex.transport_error is UnavailableReason.OFFLINE
    assert cache_store.count() == 0


def test_offline_ignores_ttl_and_marks_stale(clock: FakeClock, cache_store: CacheStore) -> None:
    online, _ = _caching(clock, cache_store, [200])
    req = make_request("crossref")
    online.send(req)
    offline = CachingTransport(OfflineTerminal(clock=clock), cache_store, CacheConfig(), offline=True)
    fresh = offline.send(req)
    assert fresh.from_cache and not fresh.stale
    clock.sleep(timedelta(days=400).total_seconds())
    sink = SnapshotBuilder()
    stale = RecordingTransport(offline, sink).send(req)
    assert stale.from_cache and stale.stale
    assert stale.retrieved_at == T0
    (ex,) = sink.exchanges.values()
    assert ex.stale and ex.from_cache
    assert ex.exchange_id == exchange_for_response(req, fresh).exchange_id
    # Online, the same expired row is a miss.
    online2, inner2 = _caching(clock, cache_store, [200])
    assert not online2.send(req).from_cache
    assert len(inner2.calls) == 1


# --------------------------------------------------------------------------- batch slices


def _batch() -> tuple[HttpRequest, list[HttpRequest]]:
    dois = ["10.1234/a", "10.1234/b", "10.1234/c"]
    parent = HttpRequest(
        provider="doi_ra",
        url="https://doi.org/ra/" + ",".join(dois),
        queries=tuple(make_doi_query("doi_ra", d) for d in dois),
    )
    singles = [
        HttpRequest(provider="doi_ra", url=f"https://doi.org/ra/{d}", queries=(make_doi_query("doi_ra", d),))
        for d in dois
    ]
    return parent, singles


def test_batch_slices_are_cached_and_linked(clock: FakeClock, cache_store: CacheStore) -> None:
    parent, singles = _batch()
    body = b'[{"DOI":"10.1234/a","RA":"Crossref"},{"DOI":"10.1234/b","RA":"DataCite"},{"DOI":"10.1234/c"}]'
    caching, inner = _caching(clock, cache_store, [(200, [("content-type", "application/json")], body)])
    resp = caching.send(parent)
    parts = [
        (singles[0], b'[{"DOI":"10.1234/a","RA":"Crossref"}]'),
        (singles[1], b'[{"DOI":"10.1234/b","RA":"DataCite"}]'),
        (singles[2], b'[{"DOI":"10.1234/c"}]'),
    ]
    assert caching.store_slices(parent, resp, parts) == 3
    parent_id = exchange_for_response(parent, resp).exchange_id
    assert cache_store.slices_of(parent_id) == tuple(sorted(s.fingerprint() for s in singles))
    hit = caching.send(singles[1])
    assert hit.from_cache and hit.body == parts[1][1]
    assert hit.retrieved_at == resp.retrieved_at
    assert len(inner.calls) == 1


def test_slices_of_uncacheable_batch_are_not_stored(clock: FakeClock, cache_store: CacheStore) -> None:
    parent, singles = _batch()
    caching, _ = _caching(clock, cache_store, [503])
    resp = caching.send(parent)
    assert caching.store_slices(parent, resp, [(singles[0], b"[]")]) == 0
    assert cache_store.count() == 0


def test_slices_must_match_the_batch(clock: FakeClock, cache_store: CacheStore) -> None:
    parent, singles = _batch()
    caching, _ = _caching(clock, cache_store, [200])
    resp = caching.send(parent)
    assert caching.store_slices(parent, make_response(singles[0]), [(singles[0], b"[]")]) == 0
    with pytest.raises(ValueError, match="batch's provider"):
        caching.store_slices(parent, resp, [(make_request("crossref"), b"{}")])
