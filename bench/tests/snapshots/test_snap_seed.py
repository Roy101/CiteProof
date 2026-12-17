"""Incremental re-recording: the recording cache is seeded with the reusable answers of an
earlier deposit, so only new, changed or previously unavailable requests are sent."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from citeproof_bench import snapshots as snap

from citeproof.adapters.storage.cache_store import CacheStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, default_user_store_path, open_database
from citeproof.model.enums import UnavailableReason
from citeproof.snapshot.bundle import export_bundle
from conftest import WHEN, fp, make_bundle, make_exchange


def _store(work: Path) -> CacheStore:
    env = snap.process_env(snap.recording_store(work), passthrough=False)
    return CacheStore(open_database(default_user_store_path(env), USER_STORE_SCHEMA))


def test_seed_category_follows_the_live_cache_rule() -> None:
    ok, body = make_exchange("crossref", "a")
    assert snap.seed_category(ok, body) == "retraction"
    dc, body = make_exchange("datacite", "b")
    assert snap.seed_category(dc, body) == "metadata"
    nf, body = make_exchange("datacite", "c", b"not found", status=404)
    assert snap.seed_category(nf, body) == "negative"
    for status in (202, 301, 403, 429, 500, 503):
        ex, body = make_exchange("openalex", f"s{status}", b"{}", status=status)
        assert snap.seed_category(ex, body) is None, status
    err, body = make_exchange("doi_ra", "t", None, status=None, error=UnavailableReason.TIMEOUT)
    assert snap.seed_category(err, body) is None
    bot, body = make_exchange(
        "dblp", "bot", b"<html><title>Making sure you're not a bot</title></html>", content_type="text/html"
    )
    assert snap.seed_category(bot, body) is None


def test_seed_loads_only_reusable_answers(tmp_path: Path) -> None:
    items = [
        make_exchange("crossref", "found"),
        make_exchange("datacite", "missing", b"nf", status=404),
        make_exchange("openalex", "limited", b"{}", status=429),
        make_exchange("doi_ra", "timeout", None, status=None, error=UnavailableReason.TIMEOUT),
    ]
    path = tmp_path / "a.cpsnap"
    path.write_bytes(export_bundle(make_bundle(items)))
    work = tmp_path / "work"
    counts = snap.seed_recording_cache(work, [path])
    assert counts["seeded"] == 2 and counts["not_reusable"] == 2
    store = _store(work)
    hit = store.get(fp("found"))
    assert hit is not None and hit.exchange == items[0][0] and hit.body == items[0][1]
    assert hit.category == "retraction"
    assert hit.expires_at - hit.stored_at == timedelta(days=snap.SEED_TTL_DAYS)
    assert store.get(fp("missing")) is not None
    assert store.get(fp("limited")) is None and store.get(fp("timeout")) is None
    # seeding again leaves the rows alone
    again = snap.seed_recording_cache(work, [path])
    assert again["already_cached"] == 2 and "seeded" not in again


def test_seed_prefers_the_earliest_answer(tmp_path: Path) -> None:
    first, b1 = make_exchange("crossref", "same", b'{"v": 1}')
    later = first.model_dump()
    later.pop("exchange_id")
    later.update(retrieved_at=WHEN + timedelta(hours=1))
    body2 = b'{"v": 2}'
    later.update(body_sha256=snap.sha256_hex(body2), body_size=len(body2))
    second = snap.Exchange.build(**later)
    p1, p2 = tmp_path / "1.cpsnap", tmp_path / "2.cpsnap"
    p1.write_bytes(export_bundle(make_bundle([(second, body2)])))
    p2.write_bytes(export_bundle(make_bundle([(first, b1)])))
    snap.seed_recording_cache(tmp_path / "work", [p1, p2])
    hit = _store(tmp_path / "work").get(fp("same"))
    assert hit is not None and hit.exchange == first and hit.body == b1
