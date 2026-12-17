"""Deterministic .cpsnap ZIP export/import (ARCHITECTURE.md section 10).

Members: ``manifest.json``, ``exchanges/<id>.json``, ``datasets/<id>.json``,
``renders/<id>.json``, ``blobs/<sha256>``; sorted, fixed timestamps (1980-01-01) and
permissions (0644), DEFLATE at a fixed level. Import whitelists member names, enforces size
limits and verifies every blob hash, every exchange/lookup/run id and the snapshot id.

Layout of the API:

* :class:`SnapshotBundle` is a *verified*, in-memory snapshot: the manifest, exactly the
  records its entries reference and exactly the blobs those records reference. It is also a
  ``snapshot.replay.SnapshotSource``, so a bundle can be replayed without a store.
  :meth:`SnapshotBundle.from_builder` and :meth:`SnapshotBundle.from_contents` build one from
  a live :class:`~citeproof.snapshot.recorder.SnapshotBuilder` or from
  ``EvidenceStore.snapshot_contents``.
* :func:`export_bundle` turns a bundle into deterministic ``.cpsnap`` bytes;
  :func:`export_snapshot` exports a stored snapshot; :func:`write_bundle` writes a file
  atomically.
* :func:`read_bundle` parses and verifies ``.cpsnap`` bytes (or a file) with
  :class:`BundleLimits`; :func:`import_bundle` additionally registers the snapshot, its
  records and blobs in an :class:`~citeproof.adapters.storage.evidence_store.EvidenceStore`
  in one transaction.

Errors: a malformed archive, an unknown or unsafe member name (zip-slip), a duplicate
member, an encrypted or oddly compressed member and an oversized member or archive raise
:class:`~citeproof.errors.SnapshotError`; any hash or id mismatch, a dangling or
unreferenced record or blob, a non-canonical record and a CRC failure raise
:class:`~citeproof.errors.IntegrityError`. Both exit with code 5.

Every record member holds the record's canonical JSON (``CPModel.canonical_json``, VOLATILE
metadata included), and import requires exactly that form, so export -> import -> export is
byte-identical. Byte identity across machines additionally assumes the same zlib DEFLATE
implementation (the level and every ZIP header field are fixed here).
"""

from __future__ import annotations

import io
import os
import re
import tempfile
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from citeproof.adapters.storage.sqlite import write_transaction
from citeproof.errors import IntegrityError, SnapshotError
from citeproof.model.base import CPModel, sha256_hex
from citeproof.model.enums import SnapshotEntryKind
from citeproof.model.snapshot import DatasetLookup, Exchange, RenderRun, SnapshotManifest

if TYPE_CHECKING:
    from citeproof.adapters.storage.evidence_store import EvidenceStore, SnapshotContents
    from citeproof.snapshot.recorder import SnapshotBuilder

__all__ = [
    "BUNDLE_SUFFIX",
    "DEFLATE_LEVEL",
    "MEMBER_NAME_RE",
    "SUPPORTED_FORMATS",
    "ZIP_DATE_TIME",
    "BundleLimits",
    "SnapshotBundle",
    "export_bundle",
    "export_snapshot",
    "import_bundle",
    "read_bundle",
    "write_bundle",
]

BUNDLE_SUFFIX = ".cpsnap"
#: The member-name whitelist. Anything else (``../x``, absolute paths, directories,
#: upper-case hex, other folders) is rejected before a single byte is decompressed.
MEMBER_NAME_RE = re.compile(
    r"^(manifest\.json|(exchanges|datasets|renders)/[0-9a-f]{64}\.json|blobs/[0-9a-f]{64})$"
)
MANIFEST_NAME = "manifest.json"
ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
DEFLATE_LEVEL = 9
#: Regular file, rw-r--r--, recorded as created on Unix so the mode is meaningful.
_EXTERNAL_ATTR = (0o100644 & 0xFFFF) << 16
_CREATE_SYSTEM_UNIX = 3
SUPPORTED_FORMATS: tuple[int, ...] = (2,)

_MIB = 1024 * 1024
_READ_CHUNK = 64 * 1024


@dataclass(frozen=True)
class BundleLimits:
    """Import limits. Sizes are *uncompressed* bytes and are enforced while reading, not
    trusted from the ZIP headers (zip bombs)."""

    max_archive_bytes: int = 1024 * _MIB
    max_members: int = 200_000
    max_member_bytes: int = 256 * _MIB
    max_total_bytes: int = 2048 * _MIB


# ---------------------------------------------------------------------------- the bundle


def _record_blobs(kind: SnapshotEntryKind, record: Exchange | DatasetLookup | RenderRun) -> tuple[str, ...]:
    """The sorted blob ids a record references (the ``SnapshotEntry.blob_ids`` it must carry)."""
    if isinstance(record, Exchange):
        return () if record.body_sha256 is None else (record.body_sha256,)
    if isinstance(record, DatasetLookup):
        return (record.rows_sha256,)
    return tuple(sorted({sha for _, sha in record.outputs}))


@dataclass(frozen=True)
class SnapshotBundle:
    """A verified snapshot with exactly the records and blobs it references.

    The constructor verifies everything (:meth:`verify`); mappings are keyed by record id
    (exchanges, datasets, renders) and by SHA-256 (blobs).
    """

    manifest: SnapshotManifest
    exchanges: Mapping[str, Exchange] = field(default_factory=dict)
    datasets: Mapping[str, DatasetLookup] = field(default_factory=dict)
    renders: Mapping[str, RenderRun] = field(default_factory=dict)
    blobs: Mapping[str, bytes] = field(default_factory=dict)
    _index: dict[tuple[str, str], str] = field(init=False, repr=False, compare=False, default_factory=dict)

    def __post_init__(self) -> None:
        # Freeze sorted copies so iteration order never depends on how the inputs were built.
        object.__setattr__(self, "exchanges", {k: self.exchanges[k] for k in sorted(self.exchanges)})
        object.__setattr__(self, "datasets", {k: self.datasets[k] for k in sorted(self.datasets)})
        object.__setattr__(self, "renders", {k: self.renders[k] for k in sorted(self.renders)})
        object.__setattr__(self, "blobs", {k: bytes(self.blobs[k]) for k in sorted(self.blobs)})
        self.verify()
        object.__setattr__(
            self, "_index", {(e.kind.value, e.fingerprint): e.record_id for e in self.manifest.entries}
        )

    # ------------------------------------------------------------------ construction
    @classmethod
    def from_builder(cls, builder: SnapshotBuilder, manifest: SnapshotManifest) -> SnapshotBundle:
        """The records and blobs of ``builder`` that ``manifest`` references."""
        return cls._select(manifest, builder.exchanges, builder.datasets, builder.renders, builder.blobs)

    @classmethod
    def from_contents(cls, contents: SnapshotContents) -> SnapshotBundle:
        """From ``EvidenceStore.snapshot_contents(snapshot_id)``."""
        return cls._select(
            contents.manifest,
            {e.exchange_id: e for e in contents.exchanges},
            {d.lookup_id: d for d in contents.datasets},
            {r.run_id: r for r in contents.renders},
            contents.blobs,
        )

    @classmethod
    def _select(
        cls,
        manifest: SnapshotManifest,
        exchanges: Mapping[str, Exchange],
        datasets: Mapping[str, DatasetLookup],
        renders: Mapping[str, RenderRun],
        blobs: Mapping[str, bytes],
    ) -> SnapshotBundle:
        ex: dict[str, Exchange] = {}
        ds: dict[str, DatasetLookup] = {}
        rr: dict[str, RenderRun] = {}
        bl: dict[str, bytes] = {}
        for entry in manifest.entries:
            rid = entry.record_id
            if entry.kind is SnapshotEntryKind.HTTP:
                if rid not in exchanges:
                    raise IntegrityError(f"snapshot references unknown exchange {rid}")
                ex[rid] = exchanges[rid]
            elif entry.kind is SnapshotEntryKind.DATASET:
                if rid not in datasets:
                    raise IntegrityError(f"snapshot references unknown dataset lookup {rid}")
                ds[rid] = datasets[rid]
            else:
                if rid not in renders:
                    raise IntegrityError(f"snapshot references unknown render run {rid}")
                rr[rid] = renders[rid]
            for sha in entry.blob_ids:
                if sha not in blobs:
                    raise IntegrityError(f"blob {sha} missing from snapshot")
                bl[sha] = blobs[sha]
        return cls(manifest=manifest, exchanges=ex, datasets=ds, renders=rr, blobs=bl)

    # ------------------------------------------------------------------ verification
    def verify(self) -> None:
        """Every id, fingerprint and hash, and exact (no dangling, no extra) references."""
        m = self.manifest
        if m.format not in SUPPORTED_FORMATS:
            raise SnapshotError(f"unsupported snapshot format {m.format}")
        if m.snapshot_id != SnapshotManifest.compute_id(m.as_of_date, m.entries, m.datasets):
            raise IntegrityError(f"snapshot {m.snapshot_id} does not match its content")
        for sha, data in self.blobs.items():
            if sha256_hex(data) != sha:
                raise IntegrityError(f"blob {sha} does not match its hash")
        tables: dict[SnapshotEntryKind, Mapping[str, Exchange | DatasetLookup | RenderRun]] = {
            SnapshotEntryKind.HTTP: self.exchanges,
            SnapshotEntryKind.DATASET: self.datasets,
            SnapshotEntryKind.RENDER: self.renders,
        }
        for kind, table in tables.items():
            for rid, rec in table.items():
                if _record_id(rec) != rid or rec.expected_id() != rid:
                    raise IntegrityError(f"{kind.value} record {rid} does not match its content")
        used_records: set[tuple[SnapshotEntryKind, str]] = set()
        used_blobs: set[str] = set()
        for entry in m.entries:
            record = tables[entry.kind].get(entry.record_id)
            if record is None:
                raise IntegrityError(
                    f"snapshot entry {entry.fingerprint} references missing "
                    f"{entry.kind.value} record {entry.record_id}"
                )
            if _record_fingerprint(record) != entry.fingerprint:
                raise IntegrityError(
                    f"snapshot entry {entry.fingerprint}: record has a different fingerprint"
                )
            if tuple(entry.blob_ids) != _record_blobs(entry.kind, record):
                raise IntegrityError(
                    f"snapshot entry {entry.fingerprint}: blob list does not match the record"
                )
            for sha in entry.blob_ids:
                if sha not in self.blobs:
                    raise IntegrityError(f"blob {sha} missing from snapshot")
                used_blobs.add(sha)
            used_records.add((entry.kind, entry.record_id))
            if (
                isinstance(record, Exchange)
                and record.body_sha256 is not None
                and len(self.blobs[record.body_sha256]) != record.body_size
            ):
                raise IntegrityError(f"exchange {record.exchange_id}: body size mismatch")
        for kind, table in tables.items():
            for rid in table:
                if (kind, rid) not in used_records:
                    raise IntegrityError(f"{kind.value} record {rid} is not referenced by the manifest")
        for sha in self.blobs:
            if sha not in used_blobs:
                raise IntegrityError(f"blob {sha} is not referenced by the manifest")

    # ------------------------------------------------------------------ SnapshotSource
    @property
    def snapshot_id(self) -> str:
        return self.manifest.snapshot_id

    def exchange(self, fingerprint: str) -> Exchange | None:
        rid = self._index.get((SnapshotEntryKind.HTTP.value, fingerprint))
        return None if rid is None else self.exchanges[rid]

    def dataset(self, fingerprint: str) -> DatasetLookup | None:
        rid = self._index.get((SnapshotEntryKind.DATASET.value, fingerprint))
        return None if rid is None else self.datasets[rid]

    def render(self, fingerprint: str) -> RenderRun | None:
        rid = self._index.get((SnapshotEntryKind.RENDER.value, fingerprint))
        return None if rid is None else self.renders[rid]

    def blob(self, sha256: str) -> bytes:
        try:
            return self.blobs[sha256]
        except KeyError:
            raise IntegrityError(f"blob {sha256} is not part of snapshot {self.snapshot_id}") from None

    # ------------------------------------------------------------------ members
    def members(self) -> dict[str, bytes]:
        """Member name -> bytes, sorted by name (the exact ZIP content)."""
        out: dict[str, bytes] = {MANIFEST_NAME: self.manifest.canonical_json()}
        for rid, ex in self.exchanges.items():
            out[f"exchanges/{rid}.json"] = ex.canonical_json()
        for rid, lk in self.datasets.items():
            out[f"datasets/{rid}.json"] = lk.canonical_json()
        for rid, run in self.renders.items():
            out[f"renders/{rid}.json"] = run.canonical_json()
        for sha, data in self.blobs.items():
            out[f"blobs/{sha}"] = data
        return {k: out[k] for k in sorted(out)}


def _record_id(record: Exchange | DatasetLookup | RenderRun) -> str:
    if isinstance(record, Exchange):
        return record.exchange_id
    if isinstance(record, DatasetLookup):
        return record.lookup_id
    return record.run_id


def _record_fingerprint(record: Exchange | DatasetLookup | RenderRun) -> str:
    if isinstance(record, Exchange):
        return record.request_fingerprint
    return record.fingerprint


# ---------------------------------------------------------------------------- export


def export_bundle(bundle: SnapshotBundle) -> bytes:
    """Deterministic ``.cpsnap`` bytes: sorted members, fixed timestamps, modes and level."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for name, data in bundle.members().items():
            info = zipfile.ZipInfo(name, date_time=ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = _CREATE_SYSTEM_UNIX
            info.external_attr = _EXTERNAL_ATTR
            zf.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=DEFLATE_LEVEL)
    return buf.getvalue()


def export_snapshot(store: EvidenceStore, snapshot_id: str) -> bytes:
    """Export a stored snapshot (``IntegrityError`` if unknown or tampered)."""
    return export_bundle(SnapshotBundle.from_contents(store.snapshot_contents(snapshot_id)))


def write_bundle(path: str | os.PathLike[str], bundle: SnapshotBundle) -> Path:
    """Write ``bundle`` to ``path`` atomically (temporary file in the same folder + rename)."""
    target = Path(path)
    data = export_bundle(bundle)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cpsnap-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return target


# ---------------------------------------------------------------------------- import


def _read_source(source: bytes | str | os.PathLike[str], limits: BundleLimits) -> bytes:
    if isinstance(source, bytes):
        data = source
    else:
        try:
            with open(source, "rb") as fh:
                data = fh.read(limits.max_archive_bytes + 1)
        except OSError as err:
            raise SnapshotError(f"cannot read snapshot bundle: {err.strerror or type(err).__name__}") from err
    if len(data) > limits.max_archive_bytes:
        raise SnapshotError(f"snapshot bundle is larger than {limits.max_archive_bytes} bytes")
    return data


def _read_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, budget: int, limits: BundleLimits) -> bytes:
    """Decompress one member, stopping as soon as it exceeds its limit (headers can lie)."""
    cap = min(limits.max_member_bytes, budget)
    chunks: list[bytes] = []
    size = 0
    try:
        with zf.open(info) as fh:
            while True:
                chunk = fh.read(_READ_CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > cap:
                    if size > limits.max_member_bytes:
                        raise SnapshotError(
                            f"member {info.filename} is larger than {limits.max_member_bytes} bytes"
                        )
                    raise SnapshotError(f"bundle content is larger than {limits.max_total_bytes} bytes")
                chunks.append(chunk)
    except zipfile.BadZipFile as err:  # includes CRC-32 mismatches
        raise IntegrityError(f"member {info.filename} is corrupt (CRC or stream error)") from err
    except (OSError, EOFError, ValueError, NotImplementedError) as err:
        raise SnapshotError(f"member {info.filename} cannot be decompressed") from err
    return b"".join(chunks)


def _parse[M: CPModel](model: type[M], data: bytes, name: str) -> M:
    try:
        obj = model.model_validate_json(data)
    except ValidationError as err:
        raise IntegrityError(
            f"member {name} is not a valid {model.__name__} ({err.error_count()} errors)"
        ) from err
    if obj.canonical_json() != data:
        raise IntegrityError(f"member {name} is not in canonical JSON form")
    return obj


def _check_infos(zf: zipfile.ZipFile, limits: BundleLimits) -> list[zipfile.ZipInfo]:
    infos = zf.infolist()
    if len(infos) > limits.max_members:
        raise SnapshotError(f"snapshot bundle has more than {limits.max_members} members")
    seen: set[str] = set()
    for info in infos:
        name = info.filename
        if not MEMBER_NAME_RE.fullmatch(name):
            raise SnapshotError(f"unexpected member name in snapshot bundle: {name!r}")
        if name in seen:
            raise SnapshotError(f"duplicate member in snapshot bundle: {name}")
        seen.add(name)
        if info.flag_bits & 0x1:
            raise SnapshotError(f"encrypted member in snapshot bundle: {name}")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise SnapshotError(f"unsupported compression for member {name}")
    for info in infos:  # sizes only after every name passed the whitelist
        if info.file_size > limits.max_member_bytes:
            raise SnapshotError(f"member {info.filename} is larger than {limits.max_member_bytes} bytes")
    if MANIFEST_NAME not in seen:
        raise SnapshotError("snapshot bundle has no manifest.json")
    return sorted(infos, key=lambda i: i.filename)


def read_bundle(
    source: bytes | str | os.PathLike[str], *, limits: BundleLimits | None = None
) -> SnapshotBundle:
    """Parse and fully verify a ``.cpsnap`` bundle (bytes or a file path)."""
    lim = limits if limits is not None else BundleLimits()
    data = _read_source(source, lim)
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, EOFError) as err:
        raise SnapshotError("not a valid snapshot bundle (ZIP archive)") from err
    manifest: SnapshotManifest | None = None
    exchanges: dict[str, Exchange] = {}
    datasets: dict[str, DatasetLookup] = {}
    renders: dict[str, RenderRun] = {}
    blobs: dict[str, bytes] = {}
    with zf:
        budget = lim.max_total_bytes
        for info in _check_infos(zf, lim):
            name = info.filename
            raw = _read_member(zf, info, budget, lim)
            budget -= len(raw)
            if name == MANIFEST_NAME:
                manifest = _parse(SnapshotManifest, raw, name)
                continue
            folder, _, base = name.partition("/")
            if folder == "blobs":
                if sha256_hex(raw) != base:
                    raise IntegrityError(f"blob {base} does not match its hash")
                blobs[base] = raw
                continue
            rid = base.removesuffix(".json")
            if folder == "exchanges":
                ex = _parse(Exchange, raw, name)
                if ex.exchange_id != rid:
                    raise IntegrityError(f"member {name} holds exchange {ex.exchange_id}")
                exchanges[rid] = ex
            elif folder == "datasets":
                lk = _parse(DatasetLookup, raw, name)
                if lk.lookup_id != rid:
                    raise IntegrityError(f"member {name} holds dataset lookup {lk.lookup_id}")
                datasets[rid] = lk
            else:
                run = _parse(RenderRun, raw, name)
                if run.run_id != rid:
                    raise IntegrityError(f"member {name} holds render run {run.run_id}")
                renders[rid] = run
    assert manifest is not None  # _check_infos requires the member
    return SnapshotBundle(
        manifest=manifest, exchanges=exchanges, datasets=datasets, renders=renders, blobs=blobs
    )


def import_bundle(
    store: EvidenceStore,
    source: bytes | str | os.PathLike[str] | SnapshotBundle,
    *,
    pinned: bool = False,
    limits: BundleLimits | None = None,
) -> SnapshotManifest:
    """Verify a bundle and register it (records, blobs, snapshot) in ``store`` atomically.

    Importing a snapshot that is already stored is idempotent (records keep the first stored
    copy, as everywhere in the evidence store); ``pinned=True`` pins it either way.
    """
    bundle = source if isinstance(source, SnapshotBundle) else read_bundle(source, limits=limits)
    with write_transaction(store.conn):
        for ex in bundle.exchanges.values():
            body = None if ex.body_sha256 is None else bundle.blobs[ex.body_sha256]
            store.record_exchange(ex, body)
        for lk in bundle.datasets.values():
            store.record_dataset(lk, bundle.blobs[lk.rows_sha256])
        for run in bundle.renders.values():
            store.record_render(run, {name: bundle.blobs[sha] for name, sha in run.outputs})
        store.save_snapshot(bundle.manifest, pinned=pinned)
    return bundle.manifest
