"""Retraction Watch CSV import into ``rw_index`` and the SQLite ``DatasetIndex`` .

The CSV is SYNTHETIC (the real data is not redistributable) but uses the real column layout
observed live (docs/research/07 section A.2): the header and every row end with a comma, DOIs
are sometimes ``unavailable``, PMIDs ``0``, dates ``M/D/YYYY H:MM`` and ``Reason`` keeps a
trailing ``;``.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.dataset_index import (
    RETRACTION_WATCH,
    RW_COLUMNS,
    SqliteDatasetIndex,
    dataset_key,
    import_retraction_watch,
    import_retraction_watch_file,
    normalize_rw_doi,
    normalize_rw_pmid,
)
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.errors import StorageError
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import IdentifierType
from citeproof.model.identifiers import Identifier
from citeproof.model.snapshot import DatasetLookup, dataset_fingerprint
from citeproof.providers.base import DatasetAnswer, DatasetIndex
from citeproof.snapshot.recorder import SnapshotBuilder
from tests.support.factories import T0

pytestmark = pytest.mark.integration

HEADER = ",".join(RW_COLUMNS) + ","


def _row(**kw: str) -> str:
    values = {c: "" for c in RW_COLUMNS}
    values.update(
        {
            "Title": "A synthetic retracted study",
            "Subject": "(BLS) Biology - Cellular;",
            "Journal": "Journal of Synthetic Results",
            "Publisher": "Example Press",
            "Country": "Nowhere",
            "Author": "Doe, Jane;Roe, Richard",
            "ArticleType": "Research Article;",
            "RetractionDate": "10/9/2025 0:00",
            "OriginalPaperDate": "3/1/2020 0:00",
            "RetractionNature": "Retraction",
            "Reason": "+Concerns/Issues About Data;+Investigation by Journal/Publisher;",
            "Paywalled": "No",
        }
    )
    values.update(kw)

    def q(v: str) -> str:
        return '"' + v.replace('"', '""') + '"' if ("," in v or '"' in v or "\n" in v) else v

    return ",".join(q(values[c]) for c in RW_COLUMNS) + ","


CSV = (
    "\n".join(
        [
            HEADER,
            _row(
                **{
                    "Record ID": "1001",
                    "OriginalPaperDOI": "10.1000/ORIG.ONE",
                    "OriginalPaperPubMedID": "31234567",
                    "RetractionDOI": "10.1000/retr.one",
                    "RetractionPubMedID": "0",
                }
            ),
            _row(
                **{
                    "Record ID": "1002",
                    "OriginalPaperDOI": "unavailable",
                    "OriginalPaperPubMedID": "0",
                    "RetractionDOI": "Unavailable",
                    "RetractionPubMedID": "",
                    "Title": 'Quoted "title", with comma\nand a line break',
                }
            ),
            _row(
                **{
                    "Record ID": "1003",
                    "OriginalPaperDOI": "https://doi.org/10.1000/orig.one",
                    "OriginalPaperPubMedID": "031234567",
                    "RetractionDOI": "10.1000/eoc.three",
                    "RetractionNature": "Expression of concern",
                }
            ),
            _row(
                **{
                    "Record ID": "1004",
                    "OriginalPaperDOI": "10.1000/two;10.1000/two.b",
                    "OriginalPaperPubMedID": "",
                    "RetractionDOI": "10.1000/retr.four",
                    "RetractionNature": "Reinstatement",
                }
            ),
        ]
    )
    + "\n"
).encode("utf-8")


@pytest.fixture
def index(user_conn: sqlite3.Connection, clock: FakeClock) -> SqliteDatasetIndex:
    import_retraction_watch(user_conn, CSV, fetched_at=T0, etag='W/"abc123"', path="/cache/rw.csv")
    return SqliteDatasetIndex(user_conn, clock=clock)


def _col(answer: DatasetAnswer, row: int, column: str) -> str:
    return dict(answer.rows[row])[column]


def test_is_a_dataset_index(index: SqliteDatasetIndex) -> None:
    assert isinstance(index, DatasetIndex)


def test_import_records_version_and_counts(user_conn: sqlite3.Connection, index: SqliteDatasetIndex) -> None:
    info = index.info(RETRACTION_WATCH)
    assert info is not None
    assert info.version == 'W/"abc123"' and info.sha256 == sha256_hex(CSV) and info.row_count == 4
    assert info.fetched_at == T0 and info.path == "/cache/rw.csv"
    assert index.versions() == {RETRACTION_WATCH: f'W/"abc123"@{sha256_hex(CSV)}'}
    assert [i.name for i in index.installed()] == [RETRACTION_WATCH]
    rows = user_conn.execute("SELECT record_id, doi, pmid FROM rw_index ORDER BY record_id").fetchall()
    assert rows == [
        ("1001", "10.1000/orig.one", "31234567"),
        ("1002", None, None),
        ("1003", "10.1000/orig.one", "31234567"),
        ("1004", "10.1000/two", None),
    ]


def test_version_falls_back_to_sha(user_conn: sqlite3.Connection) -> None:
    info = import_retraction_watch(user_conn, CSV, fetched_at=T0)
    assert info.version == f"sha256:{sha256_hex(CSV)}" and info.path is None


def test_lookup_by_original_doi_returns_all_rows_sorted(index: SqliteDatasetIndex) -> None:
    ans = index.lookup(RETRACTION_WATCH, "doi:10.1000/orig.one")
    assert ans is not None
    assert [_col(ans, i, "Record ID") for i in range(len(ans.rows))] == ["1001", "1003"]
    assert _col(ans, 1, "RetractionNature") == "Expression of concern"
    assert _col(ans, 0, "OriginalPaperDOI") == "10.1000/ORIG.ONE"  # raw value kept
    assert all(list(r) == sorted(r) for r in ans.rows)
    lk = ans.lookup
    assert lk.dataset == RETRACTION_WATCH and lk.dataset_version == 'W/"abc123"'
    assert lk.dataset_sha256 == sha256_hex(CSV) and lk.row_count == 2 and lk.retrieved_at == T0
    assert lk.fingerprint == dataset_fingerprint(RETRACTION_WATCH, 'W/"abc123"', "doi:10.1000/orig.one")
    assert lk.rows_sha256 == sha256_hex(canonical_dumps([[list(p) for p in r] for r in ans.rows]))
    assert lk.lookup_id == lk.expected_id()


@pytest.mark.parametrize(
    ("key", "records"),
    [
        ("pmid:31234567", ["1001", "1003"]),  # leading zero normalised
        ("doi:10.1000/retr.one", ["1001"]),  # the cited DOI is itself a retraction notice
        ("doi:10.1000/two", ["1004"]),
        ("doi:10.1000/two.b", ["1004"]),  # ';'-separated lists give several keys
        ("doi:10.1000/none", []),
        ("pmid:99", []),
    ],
)
def test_lookup_keys(index: SqliteDatasetIndex, key: str, records: list[str]) -> None:
    ans = index.lookup(RETRACTION_WATCH, key)
    assert ans is not None
    assert [_col(ans, i, "Record ID") for i in range(len(ans.rows))] == records
    assert ans.lookup.row_count == len(records)


def test_unavailable_and_zero_are_not_keys(user_conn: sqlite3.Connection, index: SqliteDatasetIndex) -> None:
    keys = {str(r[0]) for r in user_conn.execute("SELECT key FROM rw_keys WHERE record_id = '1002'")}
    assert keys == set()
    assert user_conn.execute("SELECT count(*) FROM rw_keys WHERE key = 'pmid:0'").fetchone()[0] == 0


def test_rows_keep_quoted_values_and_ignore_trailing_column(
    index: SqliteDatasetIndex, user_conn: sqlite3.Connection
) -> None:
    import json

    row = dict(
        json.loads(user_conn.execute("SELECT row_json FROM rw_index WHERE record_id = '1002'").fetchone()[0])
    )
    assert row["Title"] == 'Quoted "title", with comma\nand a line break'
    assert set(row) == set(RW_COLUMNS)


def test_not_installed_and_other_datasets(user_conn: sqlite3.Connection, clock: FakeClock) -> None:
    idx = SqliteDatasetIndex(user_conn, clock=clock)
    assert idx.lookup(RETRACTION_WATCH, "doi:10.1000/orig.one") is None  # => UNAVAILABLE(disabled)
    assert idx.info(RETRACTION_WATCH) is None and idx.versions() == {}
    import_retraction_watch(user_conn, CSV, fetched_at=T0)
    assert idx.lookup("ltwa", "doi:10.1000/orig.one") is None


@pytest.mark.parametrize(
    "key", ["10.1000/orig.one", "doi:10.1000/ORIG.ONE", "isbn:9780306406157", "pmid:0", "doi:"]
)
def test_malformed_keys_are_rejected(index: SqliteDatasetIndex, key: str) -> None:
    with pytest.raises(ValueError):
        index.lookup(RETRACTION_WATCH, key)


def test_dataset_key_helper() -> None:
    assert dataset_key(Identifier(type=IdentifierType.DOI, value="10.1000/x")) == "doi:10.1000/x"
    assert dataset_key(Identifier(type=IdentifierType.PMID, value="123")) == "pmid:123"
    assert dataset_key(Identifier(type=IdentifierType.ARXIV, value="2301.01234")) is None


def test_normalizers() -> None:
    assert normalize_rw_doi(" https://dx.doi.org/10.1000/AbC ") == "10.1000/abc"
    assert normalize_rw_doi("doi:10.1000/x") == "10.1000/x"
    assert normalize_rw_doi("unavailable") is None
    assert normalize_rw_doi("") is None
    assert (
        normalize_rw_pmid("0") is None and normalize_rw_pmid("") is None and normalize_rw_pmid("12a") is None
    )
    assert normalize_rw_pmid("007") == "7"


def test_lookups_are_recorded_and_replayable(user_conn: sqlite3.Connection, clock: FakeClock) -> None:
    import_retraction_watch(user_conn, CSV, fetched_at=T0, etag="e1")
    builder = SnapshotBuilder()
    store = EvidenceStore(user_conn, clock=clock)

    class Tee:
        def record_dataset(self, lookup: DatasetLookup, rows_blob: bytes) -> None:
            builder.record_dataset(lookup, rows_blob)
            store.record_dataset(lookup, rows_blob)

    idx = SqliteDatasetIndex(user_conn, clock=clock, sink=Tee())
    first = idx.lookup(RETRACTION_WATCH, "doi:10.1000/orig.one")
    clock.sleep(30)
    again = idx.lookup(RETRACTION_WATCH, "doi:10.1000/orig.one")  # same run: same record id
    missing = idx.lookup(RETRACTION_WATCH, "pmid:42")
    assert first is not None and again is not None and missing is not None
    assert first.lookup.lookup_id == again.lookup.lookup_id
    assert first.lookup.retrieved_at != again.lookup.retrieved_at  # VOLATILE only
    manifest = builder.manifest("2026-12-11", tool_version="0.1", created_at=T0, datasets=idx.versions())
    assert len(manifest.entries) == 2
    store.save_snapshot(manifest)
    src = store.snapshot_source(manifest.snapshot_id)
    recorded = src.dataset(first.lookup.fingerprint)
    assert recorded == first.lookup
    rows_blob = src.blob(recorded.rows_sha256)
    assert rows_blob == canonical_dumps([[list(p) for p in r] for r in first.rows])
    assert src.dataset(missing.lookup.fingerprint) == missing.lookup


def test_reimport_replaces_index_and_changes_fingerprints(
    user_conn: sqlite3.Connection, clock: FakeClock
) -> None:
    import_retraction_watch(user_conn, CSV, fetched_at=T0, etag="v1")
    idx = SqliteDatasetIndex(user_conn, clock=clock)
    a = idx.lookup(RETRACTION_WATCH, "doi:10.1000/two")
    smaller = (
        HEADER + "\n" + _row(**{"Record ID": "7", "OriginalPaperDOI": "10.1000/seven"}) + "\n"
    ).encode()
    import_retraction_watch(user_conn, smaller, fetched_at=T0 + timedelta(days=1), etag="v2")
    b = idx.lookup(RETRACTION_WATCH, "doi:10.1000/two")
    assert a is not None and b is not None
    assert a.lookup.row_count == 1 and b.lookup.row_count == 0
    assert a.lookup.fingerprint != b.lookup.fingerprint  # version is part of the snapshot key
    assert idx.info(RETRACTION_WATCH).row_count == 1  # type: ignore[union-attr]
    assert user_conn.execute("SELECT count(*) FROM rw_keys").fetchone()[0] == 1


def test_import_is_atomic_on_error(user_conn: sqlite3.Connection, clock: FakeClock) -> None:
    import_retraction_watch(user_conn, CSV, fetched_at=T0, etag="v1")
    dup = (HEADER + "\n" + _row(**{"Record ID": "1"}) + "\n" + _row(**{"Record ID": "1"}) + "\n").encode()
    with pytest.raises(StorageError, match="duplicate"):
        import_retraction_watch(user_conn, dup, fetched_at=T0, etag="v2")
    idx = SqliteDatasetIndex(user_conn, clock=clock)
    assert idx.info(RETRACTION_WATCH).version == "v1"  # type: ignore[union-attr]
    assert idx.lookup(RETRACTION_WATCH, "doi:10.1000/orig.one").lookup.row_count == 2  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "empty"),
        (b"\xff\xfe garbage", "UTF-8"),
        (b"a,b,c\n1,2,3\n", "missing columns"),
        ((HEADER + "\n" + _row(**{"Record ID": ""}) + "\n").encode(), "Record ID"),
        ((HEADER + "\n" + _row(**{"Record ID": "1"}) + "extra,cells\n").encode(), "more fields"),
        (("Record ID,Record ID," + HEADER + "\n").encode(), "duplicate column"),
    ],
)
def test_malformed_csv_is_a_storage_error(user_conn: sqlite3.Connection, data: bytes, message: str) -> None:
    with pytest.raises(StorageError, match=message) as info:
        import_retraction_watch(user_conn, data, fetched_at=T0)
    assert info.value.exit_code == 6


def test_bom_crlf_and_short_rows(user_conn: sqlite3.Connection, clock: FakeClock) -> None:
    short = "1,T" + "," * 13 + "10.1000/short"  # stops at OriginalPaperDOI
    data = ("﻿" + HEADER + "\r\n" + short + "\r\n\r\n").encode("utf-8")
    info = import_retraction_watch(user_conn, data, fetched_at=T0)
    assert info.row_count == 1
    ans = SqliteDatasetIndex(user_conn, clock=clock).lookup(RETRACTION_WATCH, "doi:10.1000/short")
    assert ans is not None and ans.lookup.row_count == 1 and _col(ans, 0, "Notes") == ""


def test_import_from_file(user_conn: sqlite3.Connection, tmp_path: Path) -> None:
    path = tmp_path / "retraction_watch.csv"
    path.write_bytes(CSV)
    info = import_retraction_watch_file(user_conn, path, fetched_at=T0, etag="e")
    assert info.path == str(path) and info.sha256 == sha256_hex(CSV)
    with pytest.raises(StorageError):
        import_retraction_watch_file(user_conn, tmp_path / "missing.csv", fetched_at=T0)
