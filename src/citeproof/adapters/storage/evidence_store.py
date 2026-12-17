"""Content-addressed evidence records and zlib-compressed blobs; verifies ids on write/import;
snapshot membership tables.

:class:`EvidenceStore` is the persistent side of ARCHITECTURE.md sections 8, 10 and 21 (user
store, ``$XDG_CACHE_HOME/citeproof/store.sqlite``):

* **Blobs** (``blobs``): raw response bodies, dataset rows and render outputs, keyed by
  the SHA-256 of the uncompressed bytes and stored zlib-compressed. Every read re-hashes.
* **Recorded inputs**: :class:`~citeproof.model.snapshot.Exchange`,
  :class:`~citeproof.model.snapshot.DatasetLookup` and
  :class:`~citeproof.model.snapshot.RenderRun`, plus derived
  :class:`~citeproof.model.evidence.Evidence`. Writes verify every content id
  (``expected_id()``) and every blob hash, so the same methods serve a live run and a
  bundle import; reads re-validate the stored JSON and the id. Any mismatch is an
  :class:`~citeproof.errors.IntegrityError`.
* **Snapshots** (``snapshots``, ``snapshot_entries``): a saved
  :class:`~citeproof.model.snapshot.SnapshotManifest` whose entries must all resolve to stored
  records and blobs; pinning protects a snapshot (and everything it references) from
  :meth:`EvidenceStore.prune`. :meth:`EvidenceStore.snapshot_source` returns a
  ``snapshot.replay.SnapshotSource`` over one stored snapshot.

The store satisfies the ``snapshot.recorder.SnapshotSink`` protocol (``record_exchange``,
``record_dataset``, ``record_render``) structurally. Re-inserting identical content is
idempotent (the first stored copy, including its VOLATILE metadata, is kept).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar

from pydantic import ValidationError

from citeproof.adapters.clock import Clock, SystemClock
from citeproof.adapters.storage.sqlite import (
    format_ts,
    get_blob,
    has_blob,
    put_blob,
    storage_errors,
    write_transaction,
)
from citeproof.errors import IntegrityError
from citeproof.model.base import CPModel, sha256_hex
from citeproof.model.enums import EvidenceKind, SnapshotEntryKind
from citeproof.model.evidence import Evidence
from citeproof.model.snapshot import DatasetLookup, Exchange, RenderRun, SnapshotManifest

__all__ = [
    "EvidenceStore",
    "PruneStats",
    "SnapshotContents",
    "SnapshotInfo",
    "StoreStats",
    "StoredSnapshot",
]


def _load_model[M: CPModel](model: type[M], text: str, what: str) -> M:
    try:
        return model.model_validate_json(text)
    except ValidationError as err:
        raise IntegrityError(f"stored {what} is not valid ({err.error_count()} validation errors)") from err


def _json_text(model: CPModel) -> str:
    return model.canonical_json().decode("utf-8")


@dataclass(frozen=True)
class SnapshotInfo:
    snapshot_id: str
    as_of_date: str
    created_at: str
    pinned: bool
    entry_count: int


@dataclass(frozen=True)
class SnapshotContents:
    """Everything a snapshot references, as needed by a bundle export (sorted by id)."""

    manifest: SnapshotManifest
    exchanges: tuple[Exchange, ...]
    datasets: tuple[DatasetLookup, ...]
    renders: tuple[RenderRun, ...]
    blobs: Mapping[str, bytes]


@dataclass(frozen=True)
class PruneStats:
    cache_entries: int
    snapshots: int
    evidence: int
    exchanges: int
    dataset_lookups: int
    render_runs: int
    blobs: int


@dataclass(frozen=True)
class StoreStats:
    blobs: int
    blob_bytes: int
    blob_stored_bytes: int
    exchanges: int
    evidence: int
    cache_entries: int
    dataset_lookups: int
    render_runs: int
    snapshots: int
    pinned_snapshots: int


class EvidenceStore:
    """Content-addressed records, blobs and snapshots in the user store (one connection)."""

    def __init__(self, conn: sqlite3.Connection, *, clock: Clock | None = None) -> None:
        self.conn = conn
        self._clock: Clock = clock if clock is not None else SystemClock()

    def _now(self) -> str:
        return format_ts(self._clock.now())

    # ------------------------------------------------------------------ blobs
    def put_blob(
        self, data: bytes, *, media_type: str | None = None, expected_sha256: str | None = None
    ) -> str:
        return put_blob(
            self.conn,
            data,
            stored_at=self._clock.now(),
            media_type=media_type,
            expected_sha256=expected_sha256,
        )

    def has_blob(self, sha256: str) -> bool:
        return has_blob(self.conn, sha256)

    def blob(self, sha256: str) -> bytes:
        """Verified blob bytes (``IntegrityError`` if missing or tampered)."""
        return get_blob(self.conn, sha256)

    # ------------------------------------------------------------------ exchanges
    def record_exchange(self, exchange: Exchange, body: bytes | None) -> None:
        """Store an exchange and its body blob (SnapshotSink). Verifies id and body hash."""
        if exchange.exchange_id != exchange.expected_id():
            raise IntegrityError(f"exchange {exchange.exchange_id} does not match its content")
        if exchange.body_sha256 is None:
            if body is not None:
                raise IntegrityError("a transport-error exchange has no body")
        else:
            if body is None:
                raise IntegrityError("a response exchange needs its body")
            if len(body) != exchange.body_size:
                raise IntegrityError(f"exchange {exchange.exchange_id}: body size mismatch")
        content_type = dict(exchange.response_headers).get("content-type")
        with write_transaction(self.conn), storage_errors("store exchange"):
            if body is not None:
                self.put_blob(body, media_type=content_type, expected_sha256=exchange.body_sha256)
            self.conn.execute(
                "INSERT OR IGNORE INTO exchanges(exchange_id, request_fingerprint, provider, json, "
                "blob_sha256, stored_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    exchange.exchange_id,
                    exchange.request_fingerprint,
                    exchange.provider,
                    _json_text(exchange),
                    exchange.body_sha256,
                    self._now(),
                ),
            )

    def exchange_by_id(self, exchange_id: str) -> Exchange | None:
        with storage_errors("read exchange"):
            row = self.conn.execute(
                "SELECT json, request_fingerprint, blob_sha256 FROM exchanges WHERE exchange_id = ?",
                (exchange_id,),
            ).fetchone()
        if row is None:
            return None
        ex = _load_model(Exchange, row[0], f"exchange {exchange_id}")
        if (
            ex.exchange_id != exchange_id
            or ex.expected_id() != exchange_id
            or ex.request_fingerprint != row[1]
            or ex.body_sha256 != row[2]
        ):
            raise IntegrityError(f"stored exchange {exchange_id} does not match its id (tampered)")
        return ex

    # ------------------------------------------------------------------ evidence
    def put_evidence(self, evidence: Evidence) -> None:
        if evidence.evidence_id != evidence.expected_id():
            raise IntegrityError(f"evidence {evidence.evidence_id} does not match its content")
        if evidence.exchange_id is not None and self.exchange_by_id(evidence.exchange_id) is None:
            raise IntegrityError(
                f"evidence {evidence.evidence_id} cites unknown exchange {evidence.exchange_id}"
            )
        with write_transaction(self.conn), storage_errors("store evidence"):
            self.conn.execute(
                "INSERT OR IGNORE INTO evidence(evidence_id, provider, kind, exchange_id, json, first_seen) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    evidence.evidence_id,
                    evidence.provider,
                    evidence.kind.value,
                    evidence.exchange_id,
                    _json_text(evidence),
                    self._now(),
                ),
            )

    def evidence(self, evidence_id: str) -> Evidence | None:
        with storage_errors("read evidence"):
            row = self.conn.execute(
                "SELECT json FROM evidence WHERE evidence_id = ?", (evidence_id,)
            ).fetchone()
        if row is None:
            return None
        ev = _load_model(Evidence, row[0], f"evidence {evidence_id}")
        if ev.evidence_id != evidence_id or ev.expected_id() != evidence_id:
            raise IntegrityError(f"stored evidence {evidence_id} does not match its id (tampered)")
        return ev

    def evidence_for_exchange(self, exchange_id: str) -> tuple[Evidence, ...]:
        with storage_errors("read evidence"):
            ids = [
                r[0]
                for r in self.conn.execute(
                    "SELECT evidence_id FROM evidence WHERE exchange_id = ? ORDER BY evidence_id",
                    (exchange_id,),
                )
            ]
        out = []
        for i in ids:
            ev = self.evidence(i)
            if ev is not None:
                out.append(ev)
        return tuple(out)

    # ------------------------------------------------------------------ dataset lookups
    def record_dataset(self, lookup: DatasetLookup, rows_blob: bytes) -> None:
        """Store a dataset lookup and its rows blob (SnapshotSink)."""
        if lookup.lookup_id != lookup.expected_id():
            raise IntegrityError(f"dataset lookup {lookup.lookup_id} does not match its content")
        with write_transaction(self.conn), storage_errors("store dataset lookup"):
            self.put_blob(rows_blob, media_type="application/json", expected_sha256=lookup.rows_sha256)
            self.conn.execute(
                "INSERT OR IGNORE INTO dataset_lookups(lookup_id, fingerprint, json, "
                "rows_blob_sha256, stored_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (lookup.lookup_id, lookup.fingerprint, _json_text(lookup), lookup.rows_sha256, self._now()),
            )

    def dataset_lookup_by_id(self, lookup_id: str) -> DatasetLookup | None:
        with storage_errors("read dataset lookup"):
            row = self.conn.execute(
                "SELECT json, fingerprint, rows_blob_sha256 FROM dataset_lookups WHERE lookup_id = ?",
                (lookup_id,),
            ).fetchone()
        if row is None:
            return None
        lk = _load_model(DatasetLookup, row[0], f"dataset lookup {lookup_id}")
        if (
            lk.lookup_id != lookup_id
            or lk.expected_id() != lookup_id
            or lk.fingerprint != row[1]
            or lk.rows_sha256 != row[2]
        ):
            raise IntegrityError(f"stored dataset lookup {lookup_id} does not match its id (tampered)")
        return lk

    # ------------------------------------------------------------------ render runs
    def record_render(self, run: RenderRun, outputs: Mapping[str, bytes]) -> None:
        """Store a render run and its output blobs (SnapshotSink)."""
        if run.run_id != run.expected_id():
            raise IntegrityError(f"render run {run.run_id} does not match its content")
        names = sorted(outputs)
        if names != [n for n, _ in run.outputs]:
            raise IntegrityError(f"render run {run.run_id}: outputs do not match the recorded output names")
        with write_transaction(self.conn), storage_errors("store render run"):
            for name, sha in run.outputs:
                self.put_blob(outputs[name], expected_sha256=sha)
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO render_runs(run_id, fingerprint, json, stored_at) VALUES (?, ?, ?, ?)",
                (run.run_id, run.fingerprint, _json_text(run), self._now()),
            )
            if cur.rowcount:
                self.conn.executemany(
                    "INSERT INTO render_outputs(run_id, name, blob_sha256) VALUES (?, ?, ?)",
                    [(run.run_id, name, sha) for name, sha in run.outputs],
                )

    def render_run_by_id(self, run_id: str) -> RenderRun | None:
        with storage_errors("read render run"):
            row = self.conn.execute(
                "SELECT json, fingerprint FROM render_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            outs = self.conn.execute(
                "SELECT name, blob_sha256 FROM render_outputs WHERE run_id = ? ORDER BY name", (run_id,)
            ).fetchall()
        if row is None:
            return None
        rr = _load_model(RenderRun, row[0], f"render run {run_id}")
        if (
            rr.run_id != run_id
            or rr.expected_id() != run_id
            or rr.fingerprint != row[1]
            or list(rr.outputs) != [(str(n), str(s)) for n, s in outs]
        ):
            raise IntegrityError(f"stored render run {run_id} does not match its id (tampered)")
        return rr

    # ------------------------------------------------------------------ snapshots
    def _blobs_of(self, kind: SnapshotEntryKind, record_id: str) -> tuple[str, ...]:
        if kind is SnapshotEntryKind.HTTP:
            ex = self.exchange_by_id(record_id)
            if ex is None:
                raise IntegrityError(f"snapshot references unknown exchange {record_id}")
            return () if ex.body_sha256 is None else (ex.body_sha256,)
        if kind is SnapshotEntryKind.DATASET:
            lk = self.dataset_lookup_by_id(record_id)
            if lk is None:
                raise IntegrityError(f"snapshot references unknown dataset lookup {record_id}")
            return (lk.rows_sha256,)
        rr = self.render_run_by_id(record_id)
        if rr is None:
            raise IntegrityError(f"snapshot references unknown render run {record_id}")
        return tuple(sorted({sha for _, sha in rr.outputs}))

    _FINGERPRINT_SQL: ClassVar[Mapping[SnapshotEntryKind, str]] = {
        SnapshotEntryKind.HTTP: "SELECT request_fingerprint FROM exchanges WHERE exchange_id = ?",
        SnapshotEntryKind.DATASET: "SELECT fingerprint FROM dataset_lookups WHERE lookup_id = ?",
        SnapshotEntryKind.RENDER: "SELECT fingerprint FROM render_runs WHERE run_id = ?",
    }

    def _fingerprint_of(self, kind: SnapshotEntryKind, record_id: str) -> str:
        with storage_errors("read snapshot record"):
            row = self.conn.execute(self._FINGERPRINT_SQL[kind], (record_id,)).fetchone()
        if row is None:
            raise IntegrityError(f"snapshot references unknown {kind.value} record {record_id}")
        return str(row[0])

    def save_snapshot(self, manifest: SnapshotManifest, *, pinned: bool = False) -> None:
        """Register a snapshot whose records and blobs are already stored (verified)."""
        if manifest.snapshot_id != SnapshotManifest.compute_id(
            manifest.as_of_date, manifest.entries, manifest.datasets
        ):
            raise IntegrityError(f"snapshot {manifest.snapshot_id} does not match its content")
        for entry in manifest.entries:
            blobs = self._blobs_of(entry.kind, entry.record_id)
            if self._fingerprint_of(entry.kind, entry.record_id) != entry.fingerprint:
                raise IntegrityError(
                    f"snapshot entry {entry.fingerprint}: record has a different fingerprint"
                )
            if tuple(entry.blob_ids) != blobs:
                raise IntegrityError(
                    f"snapshot entry {entry.fingerprint}: blob list does not match the record"
                )
            for sha in blobs:
                self.blob(sha)  # verifies presence and hash
        with write_transaction(self.conn), storage_errors("store snapshot"):
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO snapshots(snapshot_id, as_of_date, created_at, manifest_json, pinned) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    manifest.snapshot_id,
                    manifest.as_of_date,
                    format_ts(manifest.created_at),
                    _json_text(manifest),
                    int(pinned),
                ),
            )
            if cur.rowcount:
                self.conn.executemany(
                    "INSERT INTO snapshot_entries(snapshot_id, kind, fingerprint, "
                    "record_id) VALUES (?, ?, ?, ?)",
                    [
                        (manifest.snapshot_id, e.kind.value, e.fingerprint, e.record_id)
                        for e in manifest.entries
                    ],
                )
            elif pinned:
                self.conn.execute(
                    "UPDATE snapshots SET pinned = 1 WHERE snapshot_id = ?", (manifest.snapshot_id,)
                )

    def snapshot(self, snapshot_id: str) -> SnapshotManifest | None:
        with storage_errors("read snapshot"):
            row = self.conn.execute(
                "SELECT manifest_json, as_of_date FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)
            ).fetchone()
            entries = self.conn.execute(
                "SELECT kind, fingerprint, record_id FROM snapshot_entries WHERE snapshot_id = ? "
                "ORDER BY kind, fingerprint",
                (snapshot_id,),
            ).fetchall()
        if row is None:
            return None
        man = _load_model(SnapshotManifest, row[0], f"snapshot {snapshot_id}")
        if man.snapshot_id != snapshot_id or man.as_of_date != row[1]:
            raise IntegrityError(f"stored snapshot {snapshot_id} does not match its id (tampered)")
        if [(e.kind.value, e.fingerprint, e.record_id) for e in man.entries] != [
            (str(k), str(f), str(r)) for k, f, r in entries
        ]:
            raise IntegrityError(f"stored snapshot {snapshot_id}: entry table disagrees with the manifest")
        return man

    def list_snapshots(self) -> tuple[SnapshotInfo, ...]:
        with storage_errors("list snapshots"):
            rows = self.conn.execute(
                "SELECT s.snapshot_id, s.as_of_date, s.created_at, s.pinned, "
                "(SELECT count(*) FROM snapshot_entries e WHERE e.snapshot_id = s.snapshot_id) "
                "FROM snapshots s ORDER BY s.created_at, s.snapshot_id"
            ).fetchall()
        return tuple(SnapshotInfo(str(a), str(b), str(c), bool(d), int(n)) for a, b, c, d, n in rows)

    def set_pinned(self, snapshot_id: str, pinned: bool = True) -> None:
        with write_transaction(self.conn), storage_errors("pin snapshot"):
            cur = self.conn.execute(
                "UPDATE snapshots SET pinned = ? WHERE snapshot_id = ?", (int(pinned), snapshot_id)
            )
        if not cur.rowcount:
            raise IntegrityError(f"snapshot {snapshot_id} is not in the store")

    def delete_snapshot(self, snapshot_id: str) -> None:
        """Remove one snapshot registration (its entry rows go with it). The records and blobs
        it referenced stay until the cache is pruned; USER evidence is never touched."""
        with write_transaction(self.conn), storage_errors("remove snapshot"):
            self.conn.execute("DELETE FROM snapshot_entries WHERE snapshot_id = ?", (snapshot_id,))
            cur = self.conn.execute("DELETE FROM snapshots WHERE snapshot_id = ?", (snapshot_id,))
        if not cur.rowcount:
            raise IntegrityError(f"snapshot {snapshot_id} is not in the store")

    def is_pinned(self, snapshot_id: str) -> bool:
        with storage_errors("read snapshot"):
            row = self.conn.execute(
                "SELECT pinned FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)
            ).fetchone()
        return bool(row and row[0])

    def snapshot_source(self, snapshot_id: str) -> StoredSnapshot:
        """A replay source over one stored snapshot (``IntegrityError`` if unknown/tampered)."""
        manifest = self.snapshot(snapshot_id)
        if manifest is None:
            raise IntegrityError(f"snapshot {snapshot_id} is not in the store")
        return StoredSnapshot(self, manifest)

    def snapshot_contents(self, snapshot_id: str) -> SnapshotContents:
        """All records and blobs of a snapshot (verified), e.g. for a ``.cpsnap`` export."""
        src = self.snapshot_source(snapshot_id)
        exchanges: dict[str, Exchange] = {}
        datasets: dict[str, DatasetLookup] = {}
        renders: dict[str, RenderRun] = {}
        blobs: dict[str, bytes] = {}
        for e in src.manifest.entries:
            if e.kind is SnapshotEntryKind.HTTP:
                ex = self.exchange_by_id(e.record_id)
                assert ex is not None  # checked by snapshot()/save_snapshot
                exchanges[ex.exchange_id] = ex
            elif e.kind is SnapshotEntryKind.DATASET:
                lk = self.dataset_lookup_by_id(e.record_id)
                assert lk is not None
                datasets[lk.lookup_id] = lk
            else:
                rr = self.render_run_by_id(e.record_id)
                assert rr is not None
                renders[rr.run_id] = rr
            for sha in e.blob_ids:
                blobs[sha] = self.blob(sha)
        return SnapshotContents(
            manifest=src.manifest,
            exchanges=tuple(exchanges[k] for k in sorted(exchanges)),
            datasets=tuple(datasets[k] for k in sorted(datasets)),
            renders=tuple(renders[k] for k in sorted(renders)),
            blobs={k: blobs[k] for k in sorted(blobs)},
        )

    # ------------------------------------------------------------------ maintenance
    def prune(self, older_than: datetime) -> PruneStats:
        """Remove cache entries, unpinned snapshots, unreferenced records and blobs stored
        before ``older_than``. Pinned snapshots keep everything they reference; USER
        evidence (approval decisions) is never pruned."""
        cutoff = format_ts(older_than)
        with write_transaction(self.conn), storage_errors("prune store"):
            c = self.conn
            n_cache = c.execute("DELETE FROM http_cache WHERE stored_at < ?", (cutoff,)).rowcount
            n_snap = c.execute(
                "DELETE FROM snapshots WHERE pinned = 0 AND created_at < ?", (cutoff,)
            ).rowcount
            # Records still referenced by a (remaining) snapshot or cache entry.
            c.execute("CREATE TEMP TABLE IF NOT EXISTS prune_keep (id TEXT PRIMARY KEY) WITHOUT ROWID")
            c.execute("DELETE FROM temp.prune_keep")
            c.execute(
                "INSERT OR IGNORE INTO temp.prune_keep(id) SELECT record_id FROM snapshot_entries "
                "UNION SELECT exchange_id FROM http_cache "
                "UNION SELECT parent_exchange_id FROM http_cache WHERE parent_exchange_id IS NOT NULL"
            )
            n_ev = c.execute(
                "DELETE FROM evidence WHERE kind != ? AND (first_seen < ? OR exchange_id IN ("
                "SELECT exchange_id FROM exchanges WHERE stored_at < ? "
                "AND exchange_id NOT IN (SELECT id FROM temp.prune_keep)))",
                (EvidenceKind.USER.value, cutoff, cutoff),
            ).rowcount
            n_ex = c.execute(
                "DELETE FROM exchanges WHERE stored_at < ? "
                "AND exchange_id NOT IN (SELECT id FROM temp.prune_keep) "
                "AND exchange_id NOT IN (SELECT exchange_id FROM evidence WHERE exchange_id IS NOT NULL)",
                (cutoff,),
            ).rowcount
            n_ds = c.execute(
                "DELETE FROM dataset_lookups WHERE stored_at < ? "
                "AND lookup_id NOT IN (SELECT id FROM temp.prune_keep)",
                (cutoff,),
            ).rowcount
            n_rr = c.execute(
                "DELETE FROM render_runs WHERE stored_at < ? "
                "AND run_id NOT IN (SELECT id FROM temp.prune_keep)",
                (cutoff,),
            ).rowcount
            c.execute("DELETE FROM temp.prune_keep")
            n_blob = c.execute(
                "DELETE FROM blobs WHERE stored_at < ? AND sha256 NOT IN ("
                "SELECT blob_sha256 FROM exchanges WHERE blob_sha256 IS NOT NULL "
                "UNION SELECT rows_blob_sha256 FROM dataset_lookups "
                "UNION SELECT blob_sha256 FROM render_outputs)",
                (cutoff,),
            ).rowcount
        return PruneStats(n_cache, n_snap, n_ev, n_ex, n_ds, n_rr, n_blob)

    def stats(self) -> StoreStats:
        with storage_errors("store statistics"):
            c = self.conn

            def one(sql: str) -> int:
                row = c.execute(sql).fetchone()
                return int(row[0] or 0) if row is not None else 0

            return StoreStats(
                blobs=one("SELECT count(*) FROM blobs"),
                blob_bytes=one("SELECT sum(size) FROM blobs"),
                blob_stored_bytes=one("SELECT sum(length(zdata)) FROM blobs"),
                exchanges=one("SELECT count(*) FROM exchanges"),
                evidence=one("SELECT count(*) FROM evidence"),
                cache_entries=one("SELECT count(*) FROM http_cache"),
                dataset_lookups=one("SELECT count(*) FROM dataset_lookups"),
                render_runs=one("SELECT count(*) FROM render_runs"),
                snapshots=one("SELECT count(*) FROM snapshots"),
                pinned_snapshots=one("SELECT count(*) FROM snapshots WHERE pinned = 1"),
            )

    def vacuum(self) -> None:
        """Reclaim file space after a prune (must not run inside a transaction)."""
        with storage_errors("vacuum"):
            self.conn.execute("VACUUM")


class StoredSnapshot:
    """``snapshot.replay.SnapshotSource`` over one stored, verified snapshot."""

    def __init__(self, store: EvidenceStore, manifest: SnapshotManifest) -> None:
        self._store = store
        self.manifest = manifest
        self._index = {(e.kind.value, e.fingerprint): e for e in manifest.entries}
        self._blob_ids = frozenset(b for e in manifest.entries for b in e.blob_ids)

    def exchange(self, fingerprint: str) -> Exchange | None:
        e = self._index.get((SnapshotEntryKind.HTTP.value, fingerprint))
        if e is None:
            return None
        ex = self._store.exchange_by_id(e.record_id)
        if ex is None:
            raise IntegrityError(f"exchange {e.record_id} of snapshot {self.manifest.snapshot_id} is missing")
        return ex

    def dataset(self, fingerprint: str) -> DatasetLookup | None:
        e = self._index.get((SnapshotEntryKind.DATASET.value, fingerprint))
        if e is None:
            return None
        lk = self._store.dataset_lookup_by_id(e.record_id)
        if lk is None:
            raise IntegrityError(
                f"dataset lookup {e.record_id} of snapshot {self.manifest.snapshot_id} is missing"
            )
        return lk

    def render(self, fingerprint: str) -> RenderRun | None:
        e = self._index.get((SnapshotEntryKind.RENDER.value, fingerprint))
        if e is None:
            return None
        rr = self._store.render_run_by_id(e.record_id)
        if rr is None:
            raise IntegrityError(
                f"render run {e.record_id} of snapshot {self.manifest.snapshot_id} is missing"
            )
        return rr

    def blob(self, sha256: str) -> bytes:
        if sha256 not in self._blob_ids:
            raise IntegrityError(f"blob {sha256} is not part of snapshot {self.manifest.snapshot_id}")
        data = self._store.blob(sha256)
        if sha256_hex(data) != sha256:  # defence in depth; get_blob already verified
            raise IntegrityError(f"blob {sha256} does not match its hash")
        return data
