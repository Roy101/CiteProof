"""Recording side of snapshots: every external input of a run becomes a snapshot entry.

* :class:`SnapshotSink` is the port the recorder writes to. :class:`SnapshotBuilder` is the
  in-memory implementation (used for ``--no-store`` runs, ``--self-check`` and tests); the
  SQLite-backed sink in ``adapters.storage.evidence_store`` implements the same protocol.
* :class:`RecordingTransport` records the outcome of every request that reaches it - a
  response of any status, or a transport-level failure (timeout, DNS, offline miss, run
  budget) - as an :class:`~citeproof.model.snapshot.Exchange`. It never interprets
  responses; providers build Evidence that points at ``exchange_id``.

Invariant: one outcome per (kind, fingerprint) per run. :class:`~citeproof.providers.
transport.MemoTransport` guarantees it for HTTP; a conflicting second outcome is a
:class:`~citeproof.errors.DeterminismViolation`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Protocol

from citeproof.errors import DeterminismViolation, IntegrityError
from citeproof.model.base import sha256_hex
from citeproof.model.enums import SnapshotEntryKind
from citeproof.model.snapshot import (
    DatasetLookup,
    Exchange,
    RenderRun,
    SnapshotEntry,
    SnapshotManifest,
)
from citeproof.providers.transport import (
    HttpRequest,
    HttpResponse,
    Transport,
    TransportError,
    exchange_for_error,
    exchange_for_response,
)

__all__ = ["RecordingTransport", "SnapshotBuilder", "SnapshotSink"]


class SnapshotSink(Protocol):
    def record_exchange(self, exchange: Exchange, body: bytes | None) -> None: ...

    def record_dataset(self, lookup: DatasetLookup, rows_blob: bytes) -> None: ...

    def record_render(self, run: RenderRun, outputs: Mapping[str, bytes]) -> None: ...


class SnapshotBuilder:
    """In-memory snapshot: entries, recorded inputs and blobs. Also a replay source."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], SnapshotEntry] = {}
        self.exchanges: dict[str, Exchange] = {}
        self.datasets: dict[str, DatasetLookup] = {}
        self.renders: dict[str, RenderRun] = {}
        self.blobs: dict[str, bytes] = {}

    def _put_blob(self, data: bytes, expected: str | None = None) -> str:
        sha = sha256_hex(data)
        if expected is not None and sha != expected:
            raise IntegrityError(f"blob hash mismatch: {sha} != {expected}")
        self.blobs[sha] = data
        return sha

    def _add(self, entry: SnapshotEntry) -> None:
        key = entry.sort_key()
        old = self._entries.get(key)
        if old is not None and old.record_id != entry.record_id:
            raise DeterminismViolation(
                f"second, different outcome for {entry.kind.value} {entry.fingerprint} in one run "
                "(one outcome per fingerprint per run; is MemoTransport missing?)"
            )
        self._entries[key] = entry

    def record_exchange(self, exchange: Exchange, body: bytes | None) -> None:
        blobs: tuple[str, ...] = ()
        if exchange.body_sha256 is not None:
            if body is None:
                raise IntegrityError("a response exchange needs its body")
            blobs = (self._put_blob(body, exchange.body_sha256),)
        self._add(
            SnapshotEntry(
                kind=SnapshotEntryKind.HTTP,
                fingerprint=exchange.request_fingerprint,
                record_id=exchange.exchange_id,
                blob_ids=blobs,
            )
        )
        self.exchanges.setdefault(exchange.exchange_id, exchange)

    def record_dataset(self, lookup: DatasetLookup, rows_blob: bytes) -> None:
        self._put_blob(rows_blob, lookup.rows_sha256)
        self._add(
            SnapshotEntry(
                kind=SnapshotEntryKind.DATASET,
                fingerprint=lookup.fingerprint,
                record_id=lookup.lookup_id,
                blob_ids=(lookup.rows_sha256,),
            )
        )
        self.datasets.setdefault(lookup.lookup_id, lookup)

    def record_render(self, run: RenderRun, outputs: Mapping[str, bytes]) -> None:
        for name, sha in run.outputs:
            self._put_blob(outputs[name], sha)
        self._add(
            SnapshotEntry(
                kind=SnapshotEntryKind.RENDER,
                fingerprint=run.fingerprint,
                record_id=run.run_id,
                blob_ids=tuple(sorted({sha for _, sha in run.outputs})),
            )
        )
        self.renders.setdefault(run.run_id, run)

    # ------------------------------------------------------------------ replay source
    def exchange(self, fingerprint: str) -> Exchange | None:
        e = self._entries.get((SnapshotEntryKind.HTTP.value, fingerprint))
        return None if e is None else self.exchanges[e.record_id]

    def dataset(self, fingerprint: str) -> DatasetLookup | None:
        e = self._entries.get((SnapshotEntryKind.DATASET.value, fingerprint))
        return None if e is None else self.datasets[e.record_id]

    def render(self, fingerprint: str) -> RenderRun | None:
        e = self._entries.get((SnapshotEntryKind.RENDER.value, fingerprint))
        return None if e is None else self.renders[e.record_id]

    def blob(self, sha256: str) -> bytes:
        try:
            return self.blobs[sha256]
        except KeyError:
            raise IntegrityError(f"blob {sha256} missing from snapshot") from None

    # ------------------------------------------------------------------ manifest
    def manifest(
        self,
        as_of_date: str,
        *,
        tool_version: str,
        created_at: datetime,
        datasets: Mapping[str, str] | None = None,
    ) -> SnapshotManifest:
        entries = tuple(self._entries[k] for k in sorted(self._entries))
        ds = dict(sorted((datasets or {}).items()))
        return SnapshotManifest(
            snapshot_id=SnapshotManifest.compute_id(as_of_date, entries, ds),
            as_of_date=as_of_date,
            datasets=ds,
            entries=entries,
            tool_version=tool_version,
            created_at=created_at,
        )


class RecordingTransport:
    """Records every outcome (response or transport error) of ``inner`` into ``sink``."""

    def __init__(self, inner: Transport, sink: SnapshotSink) -> None:
        self._inner = inner
        self._sink = sink

    def send(self, request: HttpRequest) -> HttpResponse:
        try:
            response = self._inner.send(request)
        except TransportError as err:
            self._sink.record_exchange(exchange_for_error(request, err), None)
            raise
        self._sink.record_exchange(exchange_for_response(request, response), response.body)
        return response
