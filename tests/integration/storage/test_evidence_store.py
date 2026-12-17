"""Content-addressed blobs, records, evidence, snapshots, pinning and pruning ."""

from __future__ import annotations

import sqlite3
import zlib
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.errors import DeterminismViolation, IntegrityError
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import EvidenceKind, Outcome, SnapshotEntryKind, UnavailableReason
from citeproof.model.evidence import EngineInfo, Evidence
from citeproof.model.snapshot import (
    DatasetLookup,
    Exchange,
    RenderRun,
    SnapshotEntry,
    SnapshotManifest,
    dataset_fingerprint,
    render_fingerprint,
)
from citeproof.providers.transport import (
    FixtureTransport,
    HttpResponse,
    MemoTransport,
    TransportError,
    exchange_for_error,
)
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder
from citeproof.snapshot.replay import ReplayTransport
from tests.support.factories import T0, make_evidence, make_exchange, make_request, make_response

pytestmark = pytest.mark.integration

BODY = b'{"message":{}}'


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])  # noqa: S608 - test helper


def _lookup(key: str = "doi:10.1000/x", rows: bytes = b"[]\n") -> tuple[DatasetLookup, bytes]:
    lk = DatasetLookup.build(
        fingerprint=dataset_fingerprint("retraction_watch", "v1", key),
        dataset="retraction_watch",
        dataset_version="v1",
        dataset_sha256="a" * 64,
        key=key,
        row_count=0,
        rows_sha256=sha256_hex(rows),
        retrieved_at=T0,
    )
    return lk, rows


def _render(outputs: Mapping[str, bytes]) -> RenderRun:
    engine = EngineInfo(name="bibtex", version="0.99d")
    return RenderRun.build(
        fingerprint=render_fingerprint("bibtex", "1" * 64, "2" * 64, "3" * 64),
        engine=engine,
        style_sha256="1" * 64,
        input_sha256="2" * 64,
        options_sha256="3" * 64,
        exit_status=0,
        outputs=tuple(sorted((n, sha256_hex(b)) for n, b in outputs.items())),
        retrieved_at=T0,
    )


@pytest.fixture
def store(user_conn: sqlite3.Connection, clock: FakeClock) -> EvidenceStore:
    return EvidenceStore(user_conn, clock=clock)


# --------------------------------------------------------------------------- blobs


def test_blob_round_trip_and_idempotence(store: EvidenceStore) -> None:
    sha = store.put_blob(b"hello", media_type="text/plain")
    assert sha == sha256_hex(b"hello")
    assert store.blob(sha) == b"hello"
    assert store.put_blob(b"hello") == sha
    assert _count(store.conn, "blobs") == 1
    raw = store.conn.execute("SELECT zdata, size FROM blobs").fetchone()
    assert zlib.decompress(raw[0]) == b"hello" and raw[1] == 5


def test_blob_hash_verified_on_write(store: EvidenceStore) -> None:
    with pytest.raises(IntegrityError):
        store.put_blob(b"hello", expected_sha256="0" * 64)
    assert _count(store.conn, "blobs") == 0


def test_missing_blob_is_integrity_error(store: EvidenceStore) -> None:
    with pytest.raises(IntegrityError, match="missing"):
        store.blob("f" * 64)


@pytest.mark.parametrize(
    "tamper",
    [
        "UPDATE blobs SET zdata = ?",  # other content
        "UPDATE blobs SET zdata = X'00010203'",  # not zlib
        "UPDATE blobs SET size = 99",
    ],
)
def test_tampered_blob_raises_integrity_error(store: EvidenceStore, tamper: str) -> None:
    sha = store.put_blob(b"original bytes")
    args = (zlib.compress(b"forged bytes"),) if "?" in tamper else ()
    store.conn.execute(tamper, args)
    with pytest.raises(IntegrityError):
        store.blob(sha)


# --------------------------------------------------------------------------- exchanges


def test_exchange_round_trip_is_idempotent(store: EvidenceStore, clock: FakeClock) -> None:
    ex = make_exchange()
    store.record_exchange(ex, BODY)
    clock.sleep(60)
    store.record_exchange(ex, BODY)
    store.record_exchange(ex.model_copy(update={"attempts": 3}), BODY)  # VOLATILE change: same id
    assert _count(store.conn, "exchanges") == 1
    assert _count(store.conn, "blobs") == 1
    assert store.exchange_by_id(ex.exchange_id) == ex
    assert store.exchange_by_id("0" * 64) is None


def test_transport_error_exchange_has_no_blob(store: EvidenceStore) -> None:
    req = make_request()
    ex = exchange_for_error(req, TransportError(UnavailableReason.TIMEOUT, retrieved_at=T0))
    store.record_exchange(ex, None)
    assert store.exchange_by_id(ex.exchange_id) == ex
    assert _count(store.conn, "blobs") == 0
    with pytest.raises(IntegrityError):
        store.record_exchange(ex, b"body")


def test_exchange_verified_on_write(store: EvidenceStore) -> None:
    ex = make_exchange()
    with pytest.raises(IntegrityError):
        store.record_exchange(ex, b'{"other":1}')  # body hash mismatch
    with pytest.raises(IntegrityError):
        store.record_exchange(ex, None)
    with pytest.raises(IntegrityError):
        store.record_exchange(ex.model_copy(update={"exchange_id": "1" * 64}), BODY)
    with pytest.raises(IntegrityError):
        store.record_exchange(ex.model_copy(update={"status": 201}), BODY)  # content changed, id stale
    assert _count(store.conn, "exchanges") == 0
    assert _count(store.conn, "blobs") == 0


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("json", '{"not":"an exchange"}'),
        ("json", "not json"),
        ("request_fingerprint", "f" * 64),
    ],
)
def test_tampered_exchange_raises_integrity_error(store: EvidenceStore, column: str, value: str) -> None:
    ex = make_exchange()
    store.record_exchange(ex, BODY)
    store.conn.execute(f"UPDATE exchanges SET {column} = ?", (value,))  # noqa: S608 - test helper
    with pytest.raises(IntegrityError):
        store.exchange_by_id(ex.exchange_id)


def test_exchange_json_with_changed_content_but_same_id(store: EvidenceStore) -> None:
    ex = make_exchange()
    store.record_exchange(ex, BODY)
    forged = ex.model_copy(update={"status": 404}).canonical_json().decode()
    store.conn.execute("UPDATE exchanges SET json = ?", (forged,))
    with pytest.raises(IntegrityError, match="tampered"):
        store.exchange_by_id(ex.exchange_id)


# --------------------------------------------------------------------------- evidence


def test_evidence_round_trip_and_verification(store: EvidenceStore) -> None:
    ev = make_evidence()
    with pytest.raises(IntegrityError, match="unknown exchange"):
        store.put_evidence(ev)
    store.record_exchange(make_exchange(), BODY)
    store.put_evidence(ev)
    store.put_evidence(ev)
    assert _count(store.conn, "evidence") == 1
    assert store.evidence(ev.evidence_id) == ev
    assert store.evidence_for_exchange(ev.exchange_id or "") == (ev,)
    with pytest.raises(IntegrityError):
        store.put_evidence(ev.model_copy(update={"adapter_version": "9"}))
    forged = ev.model_copy(update={"adapter_version": "9"}).canonical_json().decode()
    store.conn.execute("UPDATE evidence SET json = ?", (forged,))
    with pytest.raises(IntegrityError):
        store.evidence(ev.evidence_id)


def test_dataset_and_user_evidence_without_exchange(store: EvidenceStore) -> None:
    lk, rows = _lookup()
    store.record_dataset(lk, rows)
    ev = Evidence.build(
        kind=EvidenceKind.DATASET,
        provider="retraction_watch",
        adapter_version="1",
        dataset_lookup_id=lk.lookup_id,
        dataset_version="v1",
        outcome=Outcome.NOT_FOUND,
        not_found_rule="retraction_watch.no_row@1",
        retrieved_at=T0,
    )
    store.put_evidence(ev)
    assert store.evidence(ev.evidence_id) == ev


# --------------------------------------------------------------------------- dataset lookups / renders


def test_dataset_lookup_round_trip(store: EvidenceStore) -> None:
    lk, rows = _lookup()
    store.record_dataset(lk, rows)
    store.record_dataset(lk, rows)
    assert store.dataset_lookup_by_id(lk.lookup_id) == lk
    assert _count(store.conn, "dataset_lookups") == 1
    with pytest.raises(IntegrityError):
        store.record_dataset(lk, b"[[1]]\n")
    store.conn.execute("UPDATE dataset_lookups SET json = replace(json, '\"v1\"', '\"v2\"')")
    with pytest.raises(IntegrityError):
        store.dataset_lookup_by_id(lk.lookup_id)


def test_render_run_round_trip(store: EvidenceStore) -> None:
    outputs = {"job.bbl": b"\\begin{thebibliography}{1}\n", "job.blg": b"log\n"}
    rr = _render(outputs)
    store.record_render(rr, outputs)
    store.record_render(rr, outputs)
    assert store.render_run_by_id(rr.run_id) == rr
    assert _count(store.conn, "render_outputs") == 2
    with pytest.raises(IntegrityError):
        store.record_render(rr, {"job.bbl": outputs["job.bbl"]})
    with pytest.raises(IntegrityError):
        store.record_render(rr, {**outputs, "job.bbl": b"forged"})
    store.conn.execute("DELETE FROM render_outputs WHERE name = 'job.blg'")
    with pytest.raises(IntegrityError):
        store.render_run_by_id(rr.run_id)


# --------------------------------------------------------------------------- snapshots


class _Tee:
    """Records into the in-memory builder (entries/manifest) and the persistent store."""

    def __init__(self, builder: SnapshotBuilder, store: EvidenceStore) -> None:
        self.builder = builder
        self.store = store

    def record_exchange(self, exchange: Exchange, body: bytes | None) -> None:
        self.builder.record_exchange(exchange, body)
        self.store.record_exchange(exchange, body)

    def record_dataset(self, lookup: DatasetLookup, rows_blob: bytes) -> None:
        self.builder.record_dataset(lookup, rows_blob)
        self.store.record_dataset(lookup, rows_blob)

    def record_render(self, run: RenderRun, outputs: Mapping[str, bytes]) -> None:
        self.builder.record_render(run, outputs)
        self.store.record_render(run, outputs)


def _record_run(store: EvidenceStore) -> tuple[SnapshotManifest, dict[str, object]]:
    """A run with a 200, a timeout and a 503-then-200, a dataset lookup and a render."""
    ok, slow, flaky = (
        make_request(doi="10.1000/ok"),
        make_request(doi="10.1000/slow"),
        make_request(doi="10.1000/flaky"),
    )
    fixtures: dict[str, object] = {
        ok.fingerprint(): make_response(ok, body=b'{"ok":1}'),
        slow.fingerprint(): UnavailableReason.TIMEOUT,
        flaky.fingerprint(): [make_response(flaky, status=503, body=b"busy"), make_response(flaky)],
    }
    builder = SnapshotBuilder()
    tee = _Tee(builder, store)
    transport = MemoTransport(RecordingTransport(FixtureTransport(fixtures), tee))  # type: ignore[arg-type]
    seen: dict[str, object] = {}
    for req in (ok, slow, flaky, flaky):
        try:
            seen[req.url] = transport.send(req)
        except TransportError as err:
            seen[req.url] = err.reason
    lk, rows = _lookup()
    tee.record_dataset(lk, rows)
    outputs = {"job.bbl": b"bbl\n"}
    tee.record_render(_render(outputs), outputs)
    manifest = builder.manifest(
        "2026-12-11", tool_version="0.1", created_at=T0, datasets={"rw": "v1@" + "a" * 64}
    )
    store.save_snapshot(manifest)
    return manifest, seen


def test_snapshot_save_load_and_replay(store: EvidenceStore) -> None:
    manifest, seen = _record_run(store)
    assert store.snapshot(manifest.snapshot_id) == manifest
    store.save_snapshot(manifest)  # idempotent
    assert _count(store.conn, "snapshots") == 1
    assert _count(store.conn, "snapshot_entries") == len(manifest.entries) == 5
    info = store.list_snapshots()
    assert [(i.snapshot_id, i.entry_count, i.pinned) for i in info] == [(manifest.snapshot_id, 5, False)]

    replay = ReplayTransport(store.snapshot_source(manifest.snapshot_id))
    for doi in ("10.1000/ok", "10.1000/slow", "10.1000/flaky"):
        req = make_request(doi=doi)
        try:
            got: object = replay.send(req)
        except TransportError as err:
            got = err.reason
        live = seen[req.url]
        if isinstance(live, HttpResponse):
            assert isinstance(got, HttpResponse)
            assert (got.status, got.headers, got.body) == (live.status, live.headers, live.body)
        else:
            assert got == live == UnavailableReason.TIMEOUT
    flaky = seen[make_request(doi="10.1000/flaky").url]
    assert isinstance(flaky, HttpResponse) and flaky.status == 503  # memo: one outcome per run

    src = store.snapshot_source(manifest.snapshot_id)
    lk, _ = _lookup()
    assert src.dataset(lk.fingerprint) == lk
    assert src.render(render_fingerprint("bibtex", "1" * 64, "2" * 64, "3" * 64)) is not None
    assert src.exchange("e" * 64) is None
    with pytest.raises(IntegrityError):
        src.blob(sha256_hex(b"not in this snapshot"))


def test_snapshot_contents_for_bundle_export(store: EvidenceStore) -> None:
    manifest, _ = _record_run(store)
    contents = store.snapshot_contents(manifest.snapshot_id)
    assert contents.manifest == manifest
    assert len(contents.exchanges) == 3 and len(contents.datasets) == 1 and len(contents.renders) == 1
    assert [e.exchange_id for e in contents.exchanges] == sorted(e.exchange_id for e in contents.exchanges)
    assert list(contents.blobs) == sorted(contents.blobs)
    assert all(sha256_hex(b) == k for k, b in contents.blobs.items())
    # importing the contents into a fresh store reproduces the snapshot (ids verified on import)
    other = EvidenceStore(open_database(":memory:", USER_STORE_SCHEMA), clock=FakeClock(T0))
    for sha, data in contents.blobs.items():
        other.put_blob(data, expected_sha256=sha)
    for ex in contents.exchanges:
        other.record_exchange(ex, None if ex.body_sha256 is None else contents.blobs[ex.body_sha256])
    for lk in contents.datasets:
        other.record_dataset(lk, contents.blobs[lk.rows_sha256])
    for rr in contents.renders:
        other.record_render(rr, {n: contents.blobs[s] for n, s in rr.outputs})
    other.save_snapshot(contents.manifest)
    assert other.snapshot_contents(manifest.snapshot_id) == contents


def test_snapshot_with_missing_record_is_refused(store: EvidenceStore) -> None:
    ex = make_exchange()
    entry = SnapshotEntry(
        kind=SnapshotEntryKind.HTTP, fingerprint=ex.request_fingerprint, record_id=ex.exchange_id, blob_ids=()
    )
    man = SnapshotManifest(
        snapshot_id=SnapshotManifest.compute_id("2026-12-11", (entry,)),
        as_of_date="2026-12-11",
        entries=(entry,),
        tool_version="0.1",
        created_at=T0,
    )
    with pytest.raises(IntegrityError, match="unknown exchange"):
        store.save_snapshot(man)
    store.record_exchange(ex, BODY)
    with pytest.raises(IntegrityError, match="blob list"):
        store.save_snapshot(man)  # blob_ids must list the body blob
    assert _count(store.conn, "snapshots") == 0


def test_tampered_snapshot_manifest(store: EvidenceStore) -> None:
    manifest, _ = _record_run(store)
    store.conn.execute(
        "UPDATE snapshots SET manifest_json = replace(manifest_json, '2026-12-11', '2026-12-12')"
    )
    with pytest.raises(IntegrityError):
        store.snapshot(manifest.snapshot_id)
    with pytest.raises(IntegrityError):
        store.snapshot_source(manifest.snapshot_id)


def test_tampered_blob_detected_during_replay(store: EvidenceStore) -> None:
    manifest, _ = _record_run(store)
    sha = sha256_hex(b'{"ok":1}')
    store.conn.execute("UPDATE blobs SET zdata = ? WHERE sha256 = ?", (zlib.compress(b'{"ok":2}'), sha))
    replay = ReplayTransport(store.snapshot_source(manifest.snapshot_id))
    with pytest.raises(IntegrityError):
        replay.send(make_request(doi="10.1000/ok"))


def test_empty_snapshot(store: EvidenceStore) -> None:
    man = SnapshotBuilder().manifest("2026-12-11", tool_version="0.1", created_at=T0)
    store.save_snapshot(man)
    assert store.snapshot(man.snapshot_id) == man


def test_conflicting_outcomes_still_rejected_by_builder(store: EvidenceStore) -> None:
    """The store keeps every distinct exchange; one-outcome-per-run is the builder's job."""
    req = make_request()
    a, b = make_exchange(req, make_response(req, status=503, body=b"x")), make_exchange(req)
    builder = SnapshotBuilder()
    tee = _Tee(builder, store)
    tee.record_exchange(a, b"x")
    with pytest.raises(DeterminismViolation):
        tee.record_exchange(b, BODY)


# --------------------------------------------------------------------------- pinning and pruning


def test_pin_and_prune(store: EvidenceStore, clock: FakeClock, user_db_path: Path) -> None:
    pinned_manifest, _ = _record_run(store)
    store.set_pinned(pinned_manifest.snapshot_id)
    assert store.is_pinned(pinned_manifest.snapshot_id)

    clock.sleep(10)
    other_req = make_request(doi="10.1000/unpinned")
    other_ex = make_exchange(other_req, make_response(other_req, body=b"unpinned body"))
    store.record_exchange(other_ex, b"unpinned body")
    store.put_evidence(make_evidence(request=other_req, body=b"unpinned body"))
    entry = SnapshotEntry(
        kind=SnapshotEntryKind.HTTP,
        fingerprint=other_ex.request_fingerprint,
        record_id=other_ex.exchange_id,
        blob_ids=(other_ex.body_sha256 or "",),
    )
    unpinned = SnapshotManifest(
        snapshot_id=SnapshotManifest.compute_id("2026-12-11", (entry,)),
        as_of_date="2026-12-11",
        entries=(entry,),
        tool_version="0.1",
        created_at=clock.now(),
    )
    store.save_snapshot(unpinned)
    orphan = store.put_blob(b"orphan")

    # nothing is older than the cutoff yet
    assert store.prune(T0 - timedelta(days=1)).blobs == 0

    clock.sleep(86400 * 30)
    stats = store.prune(clock.now() - timedelta(days=7))
    assert stats.snapshots == 1
    assert stats.exchanges == 1 and stats.evidence == 1
    assert stats.blobs == 2  # unpinned body + orphan
    assert store.snapshot(unpinned.snapshot_id) is None
    assert not store.has_blob(orphan)
    assert store.exchange_by_id(other_ex.exchange_id) is None

    # the pinned snapshot is still complete and replayable
    contents = store.snapshot_contents(pinned_manifest.snapshot_id)
    assert len(contents.blobs) == 4
    replay = ReplayTransport(store.snapshot_source(pinned_manifest.snapshot_id), strict=True)
    assert replay.send(make_request(doi="10.1000/ok")).body == b'{"ok":1}'

    st = store.stats()
    assert st.snapshots == st.pinned_snapshots == 1
    assert st.blob_bytes >= sum(len(b) for b in contents.blobs.values())
    store.vacuum()

    store.set_pinned(pinned_manifest.snapshot_id, False)
    assert store.prune(clock.now()).snapshots == 1
    assert store.stats().blobs == 0
    with pytest.raises(IntegrityError):
        store.set_pinned(pinned_manifest.snapshot_id)


def test_user_evidence_survives_prune(store: EvidenceStore, clock: FakeClock) -> None:
    ev = Evidence.build(
        kind=EvidenceKind.USER, provider="user", adapter_version="1", outcome=Outcome.FOUND, retrieved_at=T0
    )
    store.put_evidence(ev)
    clock.sleep(86400 * 365)
    store.prune(clock.now())
    assert store.evidence(ev.evidence_id) == ev


def test_store_persists_across_connections(user_db_path: Path, clock: FakeClock) -> None:
    conn = open_database(user_db_path, USER_STORE_SCHEMA)
    EvidenceStore(conn, clock=clock).record_exchange(make_exchange(), BODY)
    conn.close()
    conn = open_database(user_db_path, USER_STORE_SCHEMA)
    try:
        assert EvidenceStore(conn).exchange_by_id(make_exchange().exchange_id) == make_exchange()
    finally:
        conn.close()


def test_canonical_storage_of_records(store: EvidenceStore) -> None:
    ex = make_exchange()
    store.record_exchange(ex, BODY)
    stored = store.conn.execute("SELECT json FROM exchanges").fetchone()[0]
    assert stored.encode() == canonical_dumps(ex.model_dump(mode="json", by_alias=True))


@pytest.mark.property
@given(data=st.binary(max_size=4096), media=st.none() | st.sampled_from(["application/json", "text/plain"]))
@settings(max_examples=50)
def test_blob_put_is_idempotent_property(data: bytes, media: str | None) -> None:
    store = EvidenceStore(open_database(":memory:", USER_STORE_SCHEMA), clock=FakeClock(T0))
    first = store.put_blob(data, media_type=media)
    second = store.put_blob(data, media_type=media, expected_sha256=first)
    assert first == second == sha256_hex(data)
    assert store.blob(first) == data
    assert store.stats().blobs == 1
    store.conn.close()
