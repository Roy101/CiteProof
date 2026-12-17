"""Retraction Watch provider over the real SQLite ``DatasetIndex`` .

A small SYNTHETIC CSV in the real column layout (never the real data, which is not
redistributable) is imported with ``import_retraction_watch`` into a real user store. The
provider's DATASET evidence must cite the ``DatasetLookup`` the index recorded into the
snapshot, carry the dataset version, and a replay from the stored snapshot must rebuild
byte-identical calls.
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.dataset_index import (
    RETRACTION_WATCH,
    SqliteDatasetIndex,
    import_retraction_watch,
    import_retraction_watch_file,
)
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.errors import IntegrityError
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import IdentifierType, Outcome, UnavailableReason, UpdateType, WorkKind
from citeproof.model.identifiers import Identifier
from citeproof.model.record import DateParts
from citeproof.model.snapshot import DatasetLookup, dataset_fingerprint
from citeproof.providers.base import DatasetAnswer, DatasetIndex, ProviderCall, ProviderContext
from citeproof.providers.retraction_watch import NOT_FOUND_RULE, RetractionWatchProvider
from citeproof.snapshot.recorder import SnapshotBuilder
from citeproof.snapshot.replay import SnapshotSource
from tests.unit.providers_retraction_watch.helpers import csv_bytes, row

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 11, 9, 30, tzinfo=UTC)
ETAG = '"74e7b2cb9026512fe25cf03fe439bb84"'
CTX = ProviderContext(tool_version="0.1.0")

ROWS = [
    # an original paper with a retraction and an earlier correction (two RW records)
    row(
        **{
            "Record ID": "4036",
            "OriginalPaperDOI": "10.5555/S0000-0000(98)00001-X",
            "OriginalPaperPubMedID": "9500001",
            "RetractionDOI": "10.5555/S0000-0000(10)00002-Y",
            "RetractionPubMedID": "20000002",
            "RetractionDate": "2/6/2010 0:00",
            "OriginalPaperDate": "2/28/1998 0:00",
            "RetractionNature": "Retraction",
        }
    ),
    row(
        **{
            "Record ID": "17269",
            "OriginalPaperDOI": "10.5555/S0000-0000(98)00001-X",
            "OriginalPaperPubMedID": "9500001",
            "RetractionDOI": "10.5555/S0000-0000(04)00003-Z",
            "RetractionPubMedID": "0",
            "RetractionDate": "3/6/2004 0:00",
            "OriginalPaperDate": "2/28/1998 0:00",
            "RetractionNature": "Correction",
        }
    ),
    # an expression of concern later updated to retraction; DOI in upper case as published
    row(
        **{
            "Record ID": "75941",
            "OriginalPaperDOI": "10.5555/BSR20190432",
            "OriginalPaperPubMedID": "31413169",
            "RetractionDOI": "10.5555/BSR20190432_EOC",
            "RetractionPubMedID": "41065336",
            "RetractionNature": "Expression of concern",
            "Reason": "Author Unresponsive;Updated to Retraction;",
            "Title": 'A "quoted", comma-bearing title',
        }
    ),
    # no identifiers at all: indexed but unreachable by key
    row(
        **{
            "Record ID": "80000",
            "OriginalPaperDOI": "unavailable",
            "OriginalPaperPubMedID": "0",
            "RetractionDOI": "Unavailable",
            "RetractionPubMedID": "",
        }
    ),
]
CSV = csv_bytes(ROWS)


def doi(v: str) -> Identifier:
    return Identifier(type=IdentifierType.DOI, value=v)


def pmid(v: str) -> Identifier:
    return Identifier(type=IdentifierType.PMID, value=v)


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = open_database(tmp_path / "cache" / "store.sqlite", USER_STORE_SCHEMA)
    yield c
    c.close()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(T0)


class Tee:
    """Records each lookup into the run's snapshot builder and the persistent evidence store."""

    def __init__(self, builder: SnapshotBuilder, store: EvidenceStore) -> None:
        self.builder = builder
        self.store = store

    def record_dataset(self, lookup: DatasetLookup, rows_blob: bytes) -> None:
        self.builder.record_dataset(lookup, rows_blob)
        self.store.record_dataset(lookup, rows_blob)


class ReplayDatasetIndex:
    """Answers strictly from a snapshot's recorded dataset lookups (what replay must do)."""

    def __init__(self, source: SnapshotSource, versions: dict[str, str]) -> None:
        self.source = source
        self.versions = versions

    def lookup(self, dataset: str, key: str) -> DatasetAnswer | None:
        version = self.versions.get(dataset)
        if version is None:
            return None
        recorded = self.source.dataset(dataset_fingerprint(dataset, version, key))
        if recorded is None:
            return None
        blob = self.source.blob(recorded.rows_sha256)
        rows = tuple(tuple((str(c), str(v)) for c, v in r) for r in json.loads(blob))
        return DatasetAnswer(lookup=recorded, rows=rows)


def _dump(call: ProviderCall) -> bytes:
    return canonical_dumps(call.model_dump(mode="json"))


def test_index_is_a_dataset_index(conn: sqlite3.Connection, clock: FakeClock) -> None:
    assert isinstance(SqliteDatasetIndex(conn, clock=clock), DatasetIndex)


def test_not_installed_is_disabled(conn: sqlite3.Connection, clock: FakeClock) -> None:
    p = RetractionWatchProvider(SqliteDatasetIndex(conn, clock=clock), CTX)
    call = p.lookup_by_id(doi("10.5555/s0000-0000(98)00001-x"))
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.DISABLED and call.evidence == ()


def test_original_paper_lookup_end_to_end(conn: sqlite3.Connection, clock: FakeClock) -> None:
    info = import_retraction_watch(conn, CSV, fetched_at=T0, etag=ETAG)
    p = RetractionWatchProvider(SqliteDatasetIndex(conn, clock=clock), CTX)
    call = p.lookup_by_id(doi("10.5555/s0000-0000(98)00001-x"))
    assert call.result.outcome is Outcome.FOUND
    assert [r.provider_record_id for r in call.result.records] == ["4036", "17269"]
    notices = [(u.type, u.notice_doi, u.record_id, u.date) for r in call.result.records for u in r.updates]
    assert notices == [
        (
            UpdateType.RETRACTION,
            "10.5555/s0000-0000(10)00002-y",
            "4036",
            DateParts(year=2010, month=2, day=6),
        ),
        (
            UpdateType.CORRECTION,
            "10.5555/s0000-0000(04)00003-z",
            "17269",
            DateParts(year=2004, month=3, day=6),
        ),
    ]
    (ev,) = call.evidence
    assert ev.dataset_version == info.version == ETAG
    lookup_fp = dataset_fingerprint(RETRACTION_WATCH, ETAG, "doi:10.5555/s0000-0000(98)00001-x")
    assert ev.request_fingerprint == lookup_fp
    assert ev.retrieved_at == T0
    # the same paper by PMID gives the same RW records
    by_pmid = p.lookup_by_id(pmid("9500001"))
    assert [r.provider_record_id for r in by_pmid.result.records] == ["4036", "17269"]


def test_notice_lookups(conn: sqlite3.Connection, clock: FakeClock) -> None:
    import_retraction_watch(conn, CSV, fetched_at=T0, etag=ETAG)
    p = RetractionWatchProvider(SqliteDatasetIndex(conn, clock=clock), CTX)
    by_doi = p.lookup_by_id(doi("10.5555/bsr20190432_eoc"))
    (rec,) = by_doi.result.records
    assert rec.provider_record_id == "75941#notice" and rec.work_kind is WorkKind.NOTICE
    assert rec.flags == ("notice_type:expression_of_concern",)
    assert [r.target.value for r in rec.relations] == ["10.5555/bsr20190432", "31413169"]
    by_pmid = p.lookup_by_id(pmid("41065336"))
    assert [r.provider_record_id for r in by_pmid.result.records] == ["75941#notice"]


def test_absent_keys_are_not_found(conn: sqlite3.Connection, clock: FakeClock) -> None:
    import_retraction_watch(conn, CSV, fetched_at=T0, etag=ETAG)
    p = RetractionWatchProvider(SqliteDatasetIndex(conn, clock=clock), CTX)
    for ident in (doi("10.5555/never.retracted"), pmid("1"), pmid("20000003")):
        call = p.lookup_by_id(ident)
        assert call.result.outcome is Outcome.NOT_FOUND
        assert call.evidence[0].not_found_rule == NOT_FOUND_RULE


def test_lookups_are_recorded_and_replay_identically(conn: sqlite3.Connection, clock: FakeClock) -> None:
    import_retraction_watch(conn, CSV, fetched_at=T0, etag=ETAG)
    builder = SnapshotBuilder()
    store = EvidenceStore(conn, clock=clock)
    index = SqliteDatasetIndex(conn, clock=clock, sink=Tee(builder, store))
    p = RetractionWatchProvider(index, CTX)
    idents = (
        doi("10.5555/s0000-0000(98)00001-x"),
        doi("10.5555/bsr20190432_eoc"),
        pmid("31413169"),
        doi("10.5555/never.retracted"),
    )
    live = p.lookup_batch(idents)
    assert [c.result.outcome for c in live] == [Outcome.FOUND] * 3 + [Outcome.NOT_FOUND]

    # every DATASET evidence cites a recorded lookup whose rows blob it names
    for call in live:
        (ev,) = call.evidence
        assert ev.dataset_lookup_id is not None
        recorded = store.dataset_lookup_by_id(ev.dataset_lookup_id)
        assert recorded is not None and recorded.lookup_id == ev.dataset_lookup_id
        assert recorded.rows_sha256 == ev.response_sha256
        assert sha256_hex(store.blob(recorded.rows_sha256)) == ev.response_sha256
        store.put_evidence(ev)
        assert store.evidence(ev.evidence_id) == ev

    manifest = builder.manifest("2026-12-11", tool_version="0.1.0", created_at=T0, datasets=index.versions())
    assert manifest.datasets == {RETRACTION_WATCH: f"{ETAG}@{sha256_hex(CSV)}"}
    assert len(manifest.entries) == len(idents)
    store.save_snapshot(manifest)

    # replay on a "later day": answers only from the snapshot, never from rw_index
    clock.sleep(86400)
    conn.execute("DELETE FROM rw_keys")
    source = store.snapshot_source(manifest.snapshot_id)
    replay = RetractionWatchProvider(ReplayDatasetIndex(source, {RETRACTION_WATCH: ETAG}), CTX)
    replayed = replay.lookup_batch(idents)
    assert [_dump(c) for c in replayed] == [_dump(c) for c in live]

    # a key that was never looked up is not in the snapshot
    miss = replay.lookup_by_id(doi("10.5555/not.recorded"))
    assert miss.result.unavailable_reason is UnavailableReason.DISABLED


def test_tampered_snapshot_blob_is_refused(conn: sqlite3.Connection, clock: FakeClock) -> None:
    import_retraction_watch(conn, CSV, fetched_at=T0, etag=ETAG)
    builder = SnapshotBuilder()
    store = EvidenceStore(conn, clock=clock)
    index = SqliteDatasetIndex(conn, clock=clock, sink=Tee(builder, store))
    call = RetractionWatchProvider(index, CTX).lookup_by_id(pmid("9500001"))
    manifest = builder.manifest("2026-12-11", tool_version="0.1.0", created_at=T0, datasets=index.versions())
    store.save_snapshot(manifest)
    sha = call.evidence[0].response_sha256
    conn.execute("UPDATE blobs SET zdata = ? WHERE sha256 = ?", (zlib.compress(b"[]\n"), sha))
    source = store.snapshot_source(manifest.snapshot_id)
    with pytest.raises(IntegrityError):
        RetractionWatchProvider(ReplayDatasetIndex(source, {RETRACTION_WATCH: ETAG}), CTX).lookup_by_id(
            pmid("9500001")
        )


def test_reimport_changes_dataset_version_and_answers(
    conn: sqlite3.Connection, clock: FakeClock, tmp_path: Path
) -> None:
    import_retraction_watch(conn, CSV, fetched_at=T0, etag=ETAG)
    p = RetractionWatchProvider(SqliteDatasetIndex(conn, clock=clock), CTX)
    before = p.lookup_by_id(doi("10.5555/bsr20190432"))
    assert before.result.outcome is Outcome.FOUND
    updated = [r if r["Record ID"] != "75941" else {**r, "RetractionNature": "Retraction"} for r in ROWS]
    path = tmp_path / "retraction_watch.csv"
    path.write_bytes(csv_bytes(updated))
    info = import_retraction_watch_file(conn, path, fetched_at=T0 + timedelta(days=1))
    after = p.lookup_by_id(doi("10.5555/bsr20190432"))
    assert info.version == f"sha256:{sha256_hex(path.read_bytes())}"
    assert after.evidence[0].dataset_version == info.version != before.evidence[0].dataset_version
    assert [u.type for u in after.result.records[0].updates] == [UpdateType.RETRACTION]
    assert [u.type for u in before.result.records[0].updates] == [UpdateType.EXPRESSION_OF_CONCERN]
