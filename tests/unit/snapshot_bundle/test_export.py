"""Deterministic export: sorted members, fixed ZIP metadata, stable bytes."""

from __future__ import annotations

import io
import stat
import sys
import zipfile
from pathlib import Path

import pytest

from citeproof.errors import IntegrityError, SnapshotError
from citeproof.model.snapshot import SnapshotManifest
from citeproof.snapshot.bundle import (
    DEFLATE_LEVEL,
    MEMBER_NAME_RE,
    ZIP_DATE_TIME,
    SnapshotBundle,
    export_bundle,
    read_bundle,
    write_bundle,
)
from citeproof.snapshot.recorder import SnapshotBuilder
from tests.unit.snapshot_bundle.helpers import AS_OF, T0, bundle_of, full_builder, zip_members


def test_export_is_byte_stable_and_independent_of_recording_order() -> None:
    a = export_bundle(bundle_of(full_builder()))
    assert a == export_bundle(bundle_of(full_builder()))
    # Same snapshot recorded in a different order gives the same bytes.
    b1, b2 = full_builder(), SnapshotBuilder()
    for ex_id in reversed(list(b1.exchanges)):
        ex = b1.exchanges[ex_id]
        b2.record_exchange(ex, None if ex.body_sha256 is None else b1.blobs[ex.body_sha256])
    for rr in b1.renders.values():
        b2.record_render(rr, {n: b1.blobs[s] for n, s in rr.outputs})
    for lk in b1.datasets.values():
        b2.record_dataset(lk, b1.blobs[lk.rows_sha256])
    assert export_bundle(bundle_of(b2)) == a


def test_zip_metadata_is_fixed() -> None:
    data = export_bundle(bundle_of(full_builder()))
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = zf.infolist()
        assert zf.comment == b""
    names = [i.filename for i in infos]
    assert names == sorted(names)
    assert "manifest.json" in names
    for info in infos:
        assert MEMBER_NAME_RE.fullmatch(info.filename)
        assert info.date_time == ZIP_DATE_TIME
        assert info.compress_type == zipfile.ZIP_DEFLATED
        assert info.create_system == 3
        assert stat.S_IMODE(info.external_attr >> 16) == 0o644
        assert stat.S_ISREG(info.external_attr >> 16)
        assert info.extra == b""
        assert info.comment == b""
    assert DEFLATE_LEVEL == 9


def test_members_hold_canonical_records_and_raw_blobs() -> None:
    bundle = bundle_of(full_builder())
    members = zip_members(export_bundle(bundle))
    assert members["manifest.json"] == bundle.manifest.canonical_json()
    for rid, ex in bundle.exchanges.items():
        assert members[f"exchanges/{rid}.json"] == ex.canonical_json()
    for rid, lk in bundle.datasets.items():
        assert members[f"datasets/{rid}.json"] == lk.canonical_json()
    for rid, rr in bundle.renders.items():
        assert members[f"renders/{rid}.json"] == rr.canonical_json()
    for sha, blob in bundle.blobs.items():
        assert members[f"blobs/{sha}"] == blob
    # 4 exchanges (timeout, 503, 404, 200), 1 lookup, 1 render; the timeout has no blob,
    # "busy" is shared by the 503 body and job.blg, the empty stdout is a blob too.
    assert len(bundle.exchanges) == 4 and len(bundle.datasets) == 1 and len(bundle.renders) == 1
    assert len(members) == 1 + 4 + 1 + 1 + len(bundle.blobs)


def test_empty_snapshot_round_trips() -> None:
    b = SnapshotBuilder()
    bundle = bundle_of(b)
    assert bundle.manifest.entries == ()
    data = export_bundle(bundle)
    assert list(zip_members(data)) == ["manifest.json"]
    back = read_bundle(data)
    assert back == bundle and export_bundle(back) == data


def test_write_bundle_is_atomic_file_with_0644(tmp_path: Path) -> None:
    bundle = bundle_of(full_builder())
    target = write_bundle(tmp_path / "out" / "run.cpsnap", bundle)
    assert target.read_bytes() == export_bundle(bundle)
    assert sys.platform == "win32" or stat.S_IMODE(target.stat().st_mode) == 0o644
    assert sorted(p.name for p in target.parent.iterdir()) == ["run.cpsnap"]  # no temp left
    assert read_bundle(target) == bundle
    assert read_bundle(str(target)) == bundle


def test_bundle_constructor_rejects_inconsistent_contents() -> None:
    good = bundle_of(full_builder())
    extra = dict(good.blobs) | {"0" * 64: b"x"}
    with pytest.raises(IntegrityError, match="does not match its hash"):
        SnapshotBundle(good.manifest, good.exchanges, good.datasets, good.renders, extra)
    from citeproof.model.base import sha256_hex

    unreferenced = dict(good.blobs) | {sha256_hex(b"stray"): b"stray"}
    with pytest.raises(IntegrityError, match="not referenced"):
        SnapshotBundle(good.manifest, good.exchanges, good.datasets, good.renders, unreferenced)
    some_ex = dict(list(good.exchanges.items())[1:])
    with pytest.raises(IntegrityError, match="missing"):
        SnapshotBundle(good.manifest, some_ex, good.datasets, good.renders, good.blobs)
    with pytest.raises(IntegrityError, match="not referenced"):
        SnapshotBundle(
            SnapshotManifest(
                snapshot_id=SnapshotManifest.compute_id(AS_OF, ()),
                as_of_date=AS_OF,
                entries=(),
                tool_version="t",
                created_at=T0,
            ),
            good.exchanges,
        )


def test_from_builder_requires_every_referenced_record() -> None:
    b = full_builder()
    manifest = b.manifest(AS_OF, tool_version="t", created_at=T0)
    b.blobs.pop(next(iter(b.blobs)))
    with pytest.raises(IntegrityError):
        SnapshotBundle.from_builder(b, manifest)


def test_unsupported_format_is_a_snapshot_error() -> None:
    good = bundle_of(full_builder())
    m = good.manifest.model_copy(update={"format": 3})
    with pytest.raises(SnapshotError, match="unsupported snapshot format"):
        SnapshotBundle(m, good.exchanges, good.datasets, good.renders, good.blobs)


def test_snapshot_source_interface() -> None:
    bundle = bundle_of(full_builder())
    for e in bundle.manifest.entries:
        got = {"http": bundle.exchange, "dataset": bundle.dataset, "render": bundle.render}[e.kind.value](
            e.fingerprint
        )
        assert got is not None
    assert bundle.exchange("f" * 64) is None
    assert bundle.dataset("f" * 64) is None
    assert bundle.render("f" * 64) is None
    with pytest.raises(IntegrityError):
        bundle.blob("f" * 64)
