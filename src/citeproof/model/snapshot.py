"""Evidence snapshots: every external input of a run, content-addressed and replayable.

Two layers (ARCHITECTURE.md sections 8-10):

1. **Inputs recorded by the infrastructure** (this module). A transport cannot know what
   a response *means*, so it records only what happened on the wire:

   * :class:`Exchange` - one HTTP request fingerprint and either a response (status,
     allow-listed headers, body blob) or a transport error (timeout, DNS, offline miss,
     run budget exhausted). Written by ``snapshot.recorder.RecordingTransport``.
   * :class:`DatasetLookup` - one lookup in a local dataset (Retraction Watch, LTWA): the
     dataset name/version/sha, the key and the rows returned (as a blob).
   * :class:`RenderRun` - one style engine run (engine identity, style and input hashes,
     output blobs such as .bbl/.blg).

2. **Interpretations built by pure code**: :class:`~citeproof.model.evidence.Evidence`
   is built by the provider (outcome, not_found_rule, json paths) and points at its
   Exchange / DatasetLookup / RenderRun by id. Evidence is re-derived identically on
   replay, so it is not part of the snapshot.

Invariant: **one recorded outcome per (kind, fingerprint) per run.** The run memo
(``providers.transport.MemoTransport``) replays the first outcome - including an
UNAVAILABLE one - for every later identical request in the same run, so live and replay
runs see the same answers.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field, model_validator

from citeproof.model.base import (
    VOLATILE,
    CPModel,
    IsoDate,
    Sha256Hex,
    UtcDatetime,
    canonical_dumps,
    sha256_hex,
    stable_jsonable,
)
from citeproof.model.enums import SnapshotEntryKind, UnavailableReason
from citeproof.model.evidence import EngineInfo

__all__ = [
    "RESPONSE_HEADER_ALLOWLIST",
    "RESPONSE_HEADER_PREFIXES",
    "DatasetLookup",
    "Exchange",
    "RenderRun",
    "SnapshotEntry",
    "SnapshotManifest",
    "dataset_fingerprint",
    "filter_response_headers",
    "is_allowed_response_header",
    "render_fingerprint",
]

#: Response headers that are recorded and that providers may read. Anything else is dropped
#: by the innermost transport, so live and replayed runs see the same headers. Secret-bearing
#: headers (set-cookie, authorization echoes) are never on the list.
RESPONSE_HEADER_ALLOWLIST: frozenset[str] = frozenset(
    {"content-type", "retry-after", "location", "x-concurrency-limit", "etag"}
)
RESPONSE_HEADER_PREFIXES: tuple[str, ...] = ("x-ratelimit-", "x-rate-limit-")


def is_allowed_response_header(name: str) -> bool:
    n = name.lower()
    return n in RESPONSE_HEADER_ALLOWLIST or n.startswith(RESPONSE_HEADER_PREFIXES)


def filter_response_headers(headers: Any) -> tuple[tuple[str, str], ...]:
    """Lower-case, keep allow-listed names only, sort. Input: iterable of (name, value)."""
    out = [(str(k).lower(), str(v)) for k, v in headers if is_allowed_response_header(str(k))]
    return tuple(sorted(out))


def _content_id(model: CPModel, id_field: str) -> str:
    stable = stable_jsonable(model)
    stable.pop(id_field, None)
    return sha256_hex(canonical_dumps(stable))


class Exchange(CPModel):
    """What happened on the wire for one request fingerprint. Exactly one of ``status`` and
    ``transport_error`` is set. ``exchange_id`` = content hash (VOLATILE fields excluded)."""

    exchange_id: Sha256Hex
    request_fingerprint: Sha256Hex
    provider: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    method: str
    sanitized_url: str
    status: int | None = Field(default=None, ge=100, le=599)
    response_headers: tuple[tuple[str, str], ...] = ()
    body_sha256: Sha256Hex | None = None
    body_size: int | None = Field(default=None, ge=0)
    transport_error: UnavailableReason | None = None
    retrieved_at: UtcDatetime = Field(json_schema_extra=VOLATILE)
    attempts: int = Field(default=1, ge=0, json_schema_extra=VOLATILE)
    elapsed_ms: int | None = Field(default=None, ge=0, json_schema_extra=VOLATILE)
    from_cache: bool = Field(default=False, json_schema_extra=VOLATILE)
    stale: bool = Field(
        default=False, json_schema_extra=VOLATILE, description="Offline: served past its TTL."
    )

    @model_validator(mode="after")
    def _shape(self) -> Exchange:
        if (self.status is None) == (self.transport_error is None):
            raise ValueError("exactly one of status / transport_error must be set")
        if self.status is not None and (self.body_sha256 is None or self.body_size is None):
            raise ValueError("a response needs body_sha256 and body_size (empty bodies hash too)")
        if self.transport_error is not None and (self.body_sha256 or self.response_headers):
            raise ValueError("a transport error has no body and no headers")
        if self.response_headers != filter_response_headers(self.response_headers):
            raise ValueError("response_headers must be allow-listed, lower-cased and sorted")
        return self

    def expected_id(self) -> str:
        return _content_id(self, "exchange_id")

    @classmethod
    def build(cls, **fields: Any) -> Exchange:
        tmp = cls(exchange_id="0" * 64, **fields)
        return tmp.model_copy(update={"exchange_id": tmp.expected_id()})


def dataset_fingerprint(dataset: str, dataset_version: str, key: str) -> str:
    """H(dataset, version, key): the snapshot key of a dataset lookup."""
    return sha256_hex(canonical_dumps({"dataset": dataset, "version": dataset_version, "key": key}))


class DatasetLookup(CPModel):
    """One lookup in a local dataset. ``rows_sha256`` is the blob of the canonical JSON rows."""

    lookup_id: Sha256Hex
    fingerprint: Sha256Hex
    dataset: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    dataset_version: str = Field(min_length=1)
    dataset_sha256: Sha256Hex
    key: str
    row_count: int = Field(ge=0)
    rows_sha256: Sha256Hex
    retrieved_at: UtcDatetime = Field(json_schema_extra=VOLATILE)

    @model_validator(mode="after")
    def _fp(self) -> DatasetLookup:
        if self.fingerprint != dataset_fingerprint(self.dataset, self.dataset_version, self.key):
            raise ValueError("fingerprint must equal dataset_fingerprint(dataset, version, key)")
        return self

    def expected_id(self) -> str:
        return _content_id(self, "lookup_id")

    @classmethod
    def build(cls, **fields: Any) -> DatasetLookup:
        tmp = cls(lookup_id="0" * 64, **fields)
        return tmp.model_copy(update={"lookup_id": tmp.expected_id()})


def render_fingerprint(engine_name: str, style_sha256: str, input_sha256: str, options_sha256: str) -> str:
    """Snapshot key of a render. The engine VERSION is deliberately excluded so that a replay
    on another machine finds the recorded run and can then compare engine identities."""
    return sha256_hex(
        canonical_dumps(
            {"engine": engine_name, "style": style_sha256, "input": input_sha256, "options": options_sha256}
        )
    )


class RenderRun(CPModel):
    """One engine run. ``outputs`` maps fixed output names ('job.bbl', 'job.blg', 'stdout') to blobs."""

    run_id: Sha256Hex
    fingerprint: Sha256Hex
    engine: EngineInfo
    style_sha256: Sha256Hex
    input_sha256: Sha256Hex
    options_sha256: Sha256Hex
    exit_status: int | None = Field(description="None when killed (timeout/resource limit).")
    outputs: tuple[tuple[str, Sha256Hex], ...] = ()
    retrieved_at: UtcDatetime = Field(json_schema_extra=VOLATILE)
    elapsed_ms: int | None = Field(default=None, ge=0, json_schema_extra=VOLATILE)

    @model_validator(mode="after")
    def _fp(self) -> RenderRun:
        if self.fingerprint != render_fingerprint(
            self.engine.name, self.style_sha256, self.input_sha256, self.options_sha256
        ):
            raise ValueError("fingerprint must equal render_fingerprint(...)")
        names = [n for n, _ in self.outputs]
        if names != sorted(names) or len(set(names)) != len(names):
            raise ValueError("outputs must be unique and sorted by name")
        return self

    def expected_id(self) -> str:
        return _content_id(self, "run_id")

    @classmethod
    def build(cls, **fields: Any) -> RenderRun:
        tmp = cls(run_id="0" * 64, **fields)
        return tmp.model_copy(update={"run_id": tmp.expected_id()})


class SnapshotEntry(CPModel):
    """(kind, fingerprint) -> the recorded input (exchange / dataset lookup / render run) + blobs."""

    kind: SnapshotEntryKind
    fingerprint: Sha256Hex = Field(
        description="Request fingerprint, dataset_fingerprint or render_fingerprint."
    )
    record_id: Sha256Hex = Field(description="exchange_id, lookup_id or run_id.")
    blob_ids: tuple[Sha256Hex, ...] = Field(default=(), description="Sorted, unique.")

    @model_validator(mode="after")
    def _sorted(self) -> SnapshotEntry:
        if list(self.blob_ids) != sorted(set(self.blob_ids)):
            raise ValueError("blob_ids must be sorted and unique")
        return self

    def sort_key(self) -> tuple[str, str]:
        return (self.kind.value, self.fingerprint)


class SnapshotManifest(CPModel):
    """``snapshot_id`` = SHA-256 over canonical JSON of (format, as_of_date, datasets, sorted entries).

    A snapshot is ALWAYS created, also when nothing was fetched (empty ``entries``), so a
    run's reference date is always content-addressed. ``datasets`` records the
    user-fetched dataset versions the run used (name -> version/sha).

    The bundle (``.cpsnap``) is a deterministic ZIP: ``manifest.json``,
    ``exchanges/<id>.json``, ``datasets/<id>.json``, ``renders/<id>.json``,
    ``blobs/<sha256>``; entries sorted, fixed timestamps (1980-01-01), fixed permissions.
    """

    format: int = 2
    snapshot_id: Sha256Hex
    as_of_date: IsoDate
    datasets: dict[str, str] = Field(default_factory=dict)
    entries: tuple[SnapshotEntry, ...]
    tool_version: str = Field(json_schema_extra=VOLATILE)
    created_at: UtcDatetime = Field(json_schema_extra=VOLATILE)

    @staticmethod
    def compute_id(
        as_of_date: str, entries: tuple[SnapshotEntry, ...], datasets: dict[str, str] | None = None
    ) -> str:
        payload = {
            "format": 2,
            "as_of_date": as_of_date,
            "datasets": dict(sorted((datasets or {}).items())),
            "entries": [e.model_dump(mode="json") for e in sorted(entries, key=SnapshotEntry.sort_key)],
        }
        return sha256_hex(canonical_dumps(payload))

    @model_validator(mode="after")
    def _sorted_and_consistent(self) -> SnapshotManifest:
        keys = [e.sort_key() for e in self.entries]
        if keys != sorted(keys) or len(set(keys)) != len(keys):
            raise ValueError("entries must be unique and sorted by (kind, fingerprint)")
        if self.snapshot_id != self.compute_id(self.as_of_date, self.entries, self.datasets):
            raise ValueError("snapshot_id does not match content")
        return self
