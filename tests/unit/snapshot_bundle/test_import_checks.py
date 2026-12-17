"""Import rejects unsafe, oversized, unknown, tampered and inconsistent bundles (exit 5)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from citeproof.errors import IntegrityError, SnapshotError
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.snapshot.bundle import BundleLimits, export_bundle, read_bundle
from tests.unit.snapshot_bundle.helpers import bundle_of, full_builder, make_zip, zip_members


@pytest.fixture(scope="module")
def good() -> dict[str, bytes]:
    return zip_members(export_bundle(bundle_of(full_builder())))


def _first(members: dict[str, bytes], prefix: str) -> str:
    return next(n for n in sorted(members) if n.startswith(prefix))


def _reject(data: bytes, exc: type[SnapshotError], match: str, **kw: object) -> None:
    with pytest.raises(exc, match=match) as info:
        read_bundle(data, **kw)  # type: ignore[arg-type]
    assert info.value.exit_code == 5


def test_good_bundle_in_non_canonical_zip_layout_is_accepted(good: dict[str, bytes]) -> None:
    data = make_zip(reversed(list(good.items())))
    assert zip_members(export_bundle(read_bundle(data))) == good


@pytest.mark.parametrize(
    "name",
    [
        "../evil",
        "../../etc/passwd",
        "/etc/passwd",
        "blobs/../../x",
        "blobs/../manifest.json",
        "exchanges/" + "a" * 64 + ".json/../../x",
        "C:\\evil",
        "..\\evil",
        "manifest.json/",
        "blobs/",
    ],
)
def test_zip_slip_names_are_rejected(good: dict[str, bytes], name: str) -> None:
    data = make_zip([*good.items(), (name, b"x")])
    _reject(data, SnapshotError, "unexpected member name")


@pytest.mark.parametrize(
    "name",
    [
        "README.txt",
        "Manifest.json",
        "blobs/" + "A" * 64,
        "blobs/" + "a" * 63,
        "blobs/" + "a" * 64 + ".json",
        "exchanges/" + "a" * 64,
        "evidence/" + "a" * 64 + ".json",
        "datasets/" + "g" * 64 + ".json",
        "renders/sub/" + "a" * 64 + ".json",
    ],
)
def test_unknown_member_names_are_rejected(good: dict[str, bytes], name: str) -> None:
    _reject(make_zip([*good.items(), (name, b"x")]), SnapshotError, "unexpected member name")


def test_member_name_checked_before_decompression(good: dict[str, bytes]) -> None:
    # A huge bad-named member is rejected by name, never decompressed.
    data = make_zip([*good.items(), ("../bomb", b"\0" * (4 * 1024 * 1024))])
    _reject(data, SnapshotError, "unexpected member name", limits=BundleLimits(max_member_bytes=1024))


def test_oversized_member_is_rejected(good: dict[str, bytes]) -> None:
    big = b"A" * 70_000
    members = dict(good) | {f"blobs/{sha256_hex(big)}": big}
    _reject(
        make_zip(members.items()), SnapshotError, "larger than", limits=BundleLimits(max_member_bytes=65_536)
    )


def test_total_content_limit_is_enforced(good: dict[str, bytes]) -> None:
    total = sum(len(v) for v in good.values())
    _reject(
        make_zip(good.items()), SnapshotError, "larger than", limits=BundleLimits(max_total_bytes=total - 1)
    )
    read_bundle(make_zip(good.items()), limits=BundleLimits(max_total_bytes=total))


def test_archive_size_and_member_count_limits(good: dict[str, bytes], tmp_path: Path) -> None:
    data = make_zip(good.items())
    _reject(data, SnapshotError, "larger than", limits=BundleLimits(max_archive_bytes=len(data) - 1))
    p = tmp_path / "x.cpsnap"
    p.write_bytes(data)
    _reject(p, SnapshotError, "larger than", limits=BundleLimits(max_archive_bytes=len(data) - 1))  # type: ignore[arg-type]
    _reject(data, SnapshotError, "more than", limits=BundleLimits(max_members=len(good) - 1))


def test_lying_size_header_cannot_bypass_the_limit(good: dict[str, bytes]) -> None:
    """Patch the central-directory uncompressed size of a big blob to 1 byte."""
    big = b"B" * 200_000
    name = f"blobs/{sha256_hex(big)}"
    data = bytearray(make_zip([*good.items(), (name, big)]))
    # find the central directory record of `name` and claim it is 1 byte long
    pos = data.find(b"PK\x01\x02")
    while pos != -1:
        n = int.from_bytes(data[pos + 28 : pos + 30], "little")
        if data[pos + 46 : pos + 46 + n] == name.encode():
            data[pos + 24 : pos + 28] = (1).to_bytes(4, "little")
            break
        pos = data.find(b"PK\x01\x02", pos + 4)
    assert pos != -1
    # zipfile stops at the declared size, so the CRC check fails: never a silent truncation
    _reject(bytes(data), IntegrityError, "corrupt", limits=BundleLimits(max_member_bytes=65_536))


def test_duplicate_member_is_rejected(good: dict[str, bytes]) -> None:
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about duplicate names
        data = make_zip([*good.items(), ("manifest.json", good["manifest.json"])])
    _reject(data, SnapshotError, "duplicate member")


def test_missing_manifest_and_garbage_archives(good: dict[str, bytes]) -> None:
    _reject(make_zip((k, v) for k, v in good.items() if k != "manifest.json"), SnapshotError, "no manifest")
    _reject(b"not a zip at all", SnapshotError, "not a valid snapshot bundle")
    _reject(b"", SnapshotError, "not a valid snapshot bundle")
    _reject(make_zip(good.items())[:-30], SnapshotError, "not a valid snapshot bundle")


def test_missing_file_is_a_snapshot_error(tmp_path: Path) -> None:
    with pytest.raises(SnapshotError, match="cannot read"):
        read_bundle(tmp_path / "nope.cpsnap")


def test_crc_corruption_is_an_integrity_error(good: dict[str, bytes]) -> None:
    payload = b"C" * 5000
    name = f"blobs/{sha256_hex(payload)}"
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for k, v in [*good.items(), (name, payload)]:
            zf.writestr(k, v)
    data = bytearray(buf.getvalue())
    i = data.find(payload)
    data[i + 100] = ord("D")
    _reject(bytes(data), IntegrityError, "corrupt")


def test_blob_hash_mismatch(good: dict[str, bytes]) -> None:
    name = _first(good, "blobs/")
    members = dict(good) | {name: good[name] + b"tampered"}
    _reject(make_zip(members.items()), IntegrityError, "does not match its hash")


def _tamper_json(good: dict[str, bytes], name: str, **changes: object) -> bytes:
    obj = json.loads(good[name])
    obj.update(changes)
    return make_zip((dict(good) | {name: canonical_dumps(obj)}).items())


def test_exchange_id_mismatch(good: dict[str, bytes]) -> None:
    name = _first(good, "exchanges/")
    _reject(_tamper_json(good, name, sanitized_url="https://evil.example/"), IntegrityError, "does not match")


def test_exchange_volatile_tampering_is_caught_by_canonical_form(good: dict[str, bytes]) -> None:
    # VOLATILE fields are outside the content id; a re-ordered/pretty JSON is still refused.
    name = _first(good, "exchanges/")
    pretty = json.dumps(json.loads(good[name]), indent=2).encode()
    _reject(make_zip((dict(good) | {name: pretty}).items()), IntegrityError, "canonical JSON")


def test_record_stored_under_another_name(good: dict[str, bytes]) -> None:
    a, b = sorted(n for n in good if n.startswith("exchanges/"))[:2]
    members = dict(good) | {a: good[b], b: good[a]}
    _reject(make_zip(members.items()), IntegrityError, "holds exchange")


def test_dataset_and_render_id_mismatch(good: dict[str, bytes]) -> None:
    _reject(_tamper_json(good, _first(good, "datasets/"), row_count=7), IntegrityError, "does not match")
    _reject(_tamper_json(good, _first(good, "renders/"), exit_status=1), IntegrityError, "does not match")
    ds = _first(good, "datasets/")
    rn = _first(good, "renders/")
    swapped = dict(good) | {"datasets/" + "a" * 64 + ".json": good[ds]}
    del swapped[ds]
    _reject(make_zip(swapped.items()), IntegrityError, "holds dataset lookup")
    swapped = dict(good) | {"renders/" + "a" * 64 + ".json": good[rn]}
    del swapped[rn]
    _reject(make_zip(swapped.items()), IntegrityError, "holds render run")


def test_snapshot_id_mismatch(good: dict[str, bytes]) -> None:
    _reject(_tamper_json(good, "manifest.json", as_of_date="2020-01-01"), IntegrityError, "not a valid")
    _reject(_tamper_json(good, "manifest.json", snapshot_id="0" * 64), IntegrityError, "not a valid")
    _reject(_tamper_json(good, "manifest.json", format=3), SnapshotError, "unsupported snapshot format")


def test_invalid_record_json(good: dict[str, bytes]) -> None:
    name = _first(good, "exchanges/")
    _reject(make_zip((dict(good) | {name: b"{not json"}).items()), IntegrityError, "not a valid Exchange")


def test_missing_and_unreferenced_records_and_blobs(good: dict[str, bytes]) -> None:
    ex = _first(good, "exchanges/")
    _reject(make_zip((k, v) for k, v in good.items() if k != ex), IntegrityError, "missing")
    blob = _first(good, "blobs/")
    _reject(make_zip((k, v) for k, v in good.items() if k != blob), IntegrityError, "missing")
    stray = b"stray blob"
    _reject(
        make_zip([*good.items(), (f"blobs/{sha256_hex(stray)}", stray)]), IntegrityError, "not referenced"
    )


def test_encrypted_flag_is_rejected(good: dict[str, bytes]) -> None:
    data = bytearray(make_zip(good.items()))
    pos = data.find(b"PK\x01\x02")
    flags = int.from_bytes(data[pos + 8 : pos + 10], "little") | 0x1
    data[pos + 8 : pos + 10] = flags.to_bytes(2, "little")
    _reject(bytes(data), SnapshotError, "encrypted")


def test_unsupported_compression_is_rejected(good: dict[str, bytes]) -> None:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_BZIP2) as zf:
        for k, v in good.items():
            zf.writestr(k, v)
    _reject(buf.getvalue(), SnapshotError, "unsupported compression")
