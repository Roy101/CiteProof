"""Bundles and the evidence store, and replay after a bundle round trip (timeout, 503-then-200)."""

from __future__ import annotations

import sqlite3
import zlib
from collections.abc import Iterator
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.errors import IntegrityError, SnapshotMissError
from citeproof.model.enums import UnavailableReason
from citeproof.providers.transport import MemoTransport
from citeproof.snapshot.bundle import (
    SnapshotBundle,
    export_bundle,
    export_snapshot,
    import_bundle,
    read_bundle,
    write_bundle,
)
from citeproof.snapshot.recorder import SnapshotBuilder
from citeproof.snapshot.replay import ReplayTransport
from tests.unit.snapshot_bundle.helpers import (
    AS_OF,
    T0,
    bundle_of,
    full_builder,
    make_zip,
    outcomes,
    record_run,
    req,
    zip_members,
)

pytestmark = pytest.mark.integration


def _open(path: Path) -> Iterator[EvidenceStore]:
    conn = open_database(path, USER_STORE_SCHEMA)
    try:
        yield EvidenceStore(conn, clock=FakeClock(T0))
    finally:
        conn.close()


@pytest.fixture
def store(tmp_path: Path) -> Iterator[EvidenceStore]:
    yield from _open(tmp_path / "a" / "store.sqlite")


@pytest.fixture
def other_store(tmp_path: Path) -> Iterator[EvidenceStore]:
    yield from _open(tmp_path / "b" / "store.sqlite")


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])  # noqa: S608 (fixed names)


# ---------------------------------------------------------------------- replay


def test_timeout_and_503_then_200_replay_identically_after_round_trip(tmp_path: Path) -> None:
    builder = SnapshotBuilder()
    live = record_run(builder)
    # The memo makes both "flaky" requests see the first outcome (503), the timeout stays one.
    assert live[1] == ("error", "timeout")
    assert live[2][:2] == ("response", 503) and live[4] == live[2]

    data = export_bundle(bundle_of(builder))
    path = tmp_path / "run.cpsnap"
    path.write_bytes(data)
    bundle = read_bundle(path)

    replayed = outcomes(MemoTransport(ReplayTransport(bundle, strict=True)))
    assert replayed == live
    # without the memo, every request still replays the single recorded outcome
    assert outcomes(ReplayTransport(bundle, strict=True)) == live
    flaky = bundle.exchange(req("10.1234/flaky").fingerprint())
    assert (
        flaky is not None
        and flaky.status == 503
        and flaky.response_headers
        == (
            ("content-type", "text/plain"),
            ("retry-after", "5"),
        )
    )
    timeout = bundle.exchange(req("10.1234/timeout").fingerprint())
    assert timeout is not None and timeout.transport_error is UnavailableReason.TIMEOUT


def test_replay_from_an_imported_bundle_on_another_store(
    store: EvidenceStore, other_store: EvidenceStore
) -> None:
    live = record_run(store)  # the SQLite store is the live sink
    builder = SnapshotBuilder()
    record_run(builder)
    manifest = builder.manifest(AS_OF, tool_version="0.1.0", created_at=T0)
    store.save_snapshot(manifest)

    data = export_snapshot(store, manifest.snapshot_id)
    assert data == export_bundle(bundle_of(builder))  # store and in-memory exports agree

    imported = import_bundle(other_store, data, pinned=True)
    assert imported.snapshot_id == manifest.snapshot_id
    assert other_store.is_pinned(manifest.snapshot_id)
    source = other_store.snapshot_source(manifest.snapshot_id)
    assert outcomes(MemoTransport(ReplayTransport(source, strict=True))) == live
    assert export_snapshot(other_store, manifest.snapshot_id) == data
    with pytest.raises(SnapshotMissError):
        ReplayTransport(source, strict=True).send(req("10.1234/unknown"))


def test_replay_miss_from_bundle_is_lenient_unavailable() -> None:
    bundle = bundle_of(full_builder())
    assert outcomes(ReplayTransport(bundle), ["10.1234/unknown"]) == [("error", "not_in_snapshot")]


# ---------------------------------------------------------------------- store registration


def test_import_registers_records_blobs_and_snapshot(store: EvidenceStore) -> None:
    bundle = bundle_of(full_builder())
    data = export_bundle(bundle)
    manifest = import_bundle(store, data)
    assert [s.snapshot_id for s in store.list_snapshots()] == [manifest.snapshot_id]
    assert not store.is_pinned(manifest.snapshot_id)
    for rid in bundle.exchanges:
        assert store.exchange_by_id(rid) == bundle.exchanges[rid]
    for rid in bundle.datasets:
        assert store.dataset_lookup_by_id(rid) == bundle.datasets[rid]
    for rid in bundle.renders:
        assert store.render_run_by_id(rid) == bundle.renders[rid]
    for sha, blob in bundle.blobs.items():
        assert store.blob(sha) == blob
    src = store.snapshot_source(manifest.snapshot_id)
    for e in manifest.entries:
        assert {"http": src.exchange, "dataset": src.dataset, "render": src.render}[e.kind.value](
            e.fingerprint
        ) is not None
    # re-import with pinned=True pins the existing snapshot
    import_bundle(store, bundle, pinned=True)
    assert store.is_pinned(manifest.snapshot_id)
    assert len(store.list_snapshots()) == 1


def test_rejected_bundle_writes_nothing(store: EvidenceStore) -> None:
    good = zip_members(export_bundle(bundle_of(full_builder())))
    blob = next(n for n in sorted(good) if n.startswith("blobs/"))
    bad = make_zip((dict(good) | {blob: b"tampered"}).items())
    with pytest.raises(IntegrityError):
        import_bundle(store, bad)
    for table in ("snapshots", "snapshot_entries", "exchanges", "dataset_lookups", "render_runs", "blobs"):
        assert _count(store.conn, table) == 0, table


def test_import_is_atomic_when_the_store_rejects_a_record(
    store: EvidenceStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = bundle_of(full_builder())

    def boom(*_a: object, **_k: object) -> None:
        raise IntegrityError("simulated failure while registering the snapshot")

    monkeypatch.setattr(store, "save_snapshot", boom)
    with pytest.raises(IntegrityError, match="simulated"):
        import_bundle(store, bundle)
    for table in ("snapshots", "exchanges", "dataset_lookups", "render_runs", "blobs"):
        assert _count(store.conn, table) == 0, table


def test_export_of_unknown_or_tampered_snapshot(store: EvidenceStore) -> None:
    with pytest.raises(IntegrityError):
        export_snapshot(store, "0" * 64)
    manifest = import_bundle(store, bundle_of(full_builder()))
    store.conn.execute(
        "UPDATE blobs SET zdata = ? WHERE sha256 = (SELECT min(sha256) FROM blobs)", (zlib.compress(b"x"),)
    )
    with pytest.raises(IntegrityError):
        export_snapshot(store, manifest.snapshot_id)


def test_written_file_imports(store: EvidenceStore, tmp_path: Path) -> None:
    bundle = bundle_of(full_builder())
    path = write_bundle(tmp_path / "s.cpsnap", bundle)
    manifest = import_bundle(store, path)
    assert SnapshotBundle.from_contents(store.snapshot_contents(manifest.snapshot_id)) == bundle
