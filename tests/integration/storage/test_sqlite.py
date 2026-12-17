"""Connections, pragmas, migrations, transactions, concurrency and error mapping ."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

import pytest

from citeproof.adapters.storage.sqlite import (
    PROJECT_STORE_SCHEMA,
    USER_STORE_SCHEMA,
    Migration,
    Schema,
    connect,
    connection_factory,
    default_user_store_path,
    migrate,
    open_database,
    project_store_path,
    user_version,
    write_transaction,
)
from citeproof.errors import CiteProofError, StorageError

pytestmark = pytest.mark.integration

USER_TABLES = {
    "blobs",
    "exchanges",
    "evidence",
    "http_cache",
    "dataset_lookups",
    "render_runs",
    "render_outputs",
    "snapshots",
    "snapshot_entries",
    "datasets",
    "rw_index",
    "rw_keys",
    "provider_daily_requests",
    "provider_budget_spent",
}
PROJECT_TABLES = {
    "projects",
    "blobs",
    "inputs",
    "runs",
    "approvals",
    "suppressions",
    "baselines",
    "rule_config",
}


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(r[0]) for r in rows if not str(r[0]).startswith("sqlite_")}


def test_connection_pragmas(tmp_path: Path) -> None:
    conn = connect(tmp_path / "a" / "b.sqlite", busy_timeout_ms=1234)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 1234
        assert conn.isolation_level is None  # explicit BEGIN IMMEDIATE transactions only
    finally:
        conn.close()


def test_negative_busy_timeout_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        connect(tmp_path / "x.sqlite", busy_timeout_ms=-1)


@pytest.mark.parametrize(
    ("schema", "tables"), [(USER_STORE_SCHEMA, USER_TABLES), (PROJECT_STORE_SCHEMA, PROJECT_TABLES)]
)
def test_migrate_empty_database_to_latest(tmp_path: Path, schema: Schema, tables: set[str]) -> None:
    conn = connect(tmp_path / "db.sqlite")
    try:
        assert user_version(conn) == 0
        assert _tables(conn) == set()
        assert migrate(conn, schema) == schema.latest
        assert user_version(conn) == schema.latest >= 1
        assert _tables(conn) == tables
        # idempotent: a second migrate is a no-op
        assert migrate(conn, schema) == schema.latest
        assert _tables(conn) == tables
    finally:
        conn.close()


def test_stepwise_migration_from_older_version(tmp_path: Path) -> None:
    v1 = Migration(1, "t", ("CREATE TABLE t (a INTEGER)",))
    v2 = Migration(2, "t.b", ("ALTER TABLE t ADD COLUMN b TEXT", "CREATE INDEX t_b ON t(b)"))
    path = tmp_path / "s.sqlite"
    conn = open_database(path, Schema("test", (v1,)))
    conn.execute("INSERT INTO t(a) VALUES (1)")
    conn.close()
    conn = open_database(path, Schema("test", (v1, v2)))
    try:
        assert user_version(conn) == 2
        assert conn.execute("SELECT a, b FROM t").fetchall() == [(1, None)]
    finally:
        conn.close()


def test_failed_migration_rolls_back_completely(tmp_path: Path) -> None:
    bad = Schema(
        "bad",
        (Migration(1, "ok", ("CREATE TABLE ok (a)",)), Migration(2, "broken", ("CREATE TABLE ok (a)",))),
    )
    conn = connect(tmp_path / "s.sqlite")
    try:
        with pytest.raises(StorageError):
            migrate(conn, bad)
        assert user_version(conn) == 0
        assert _tables(conn) == set()
    finally:
        conn.close()


def test_newer_database_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "s.sqlite"
    conn = open_database(path, USER_STORE_SCHEMA)
    conn.execute(f"PRAGMA user_version = {USER_STORE_SCHEMA.latest + 1}")
    conn.close()
    with pytest.raises(StorageError, match="newer"):
        open_database(path, USER_STORE_SCHEMA)


def test_schema_versions_must_be_contiguous() -> None:
    with pytest.raises(ValueError):
        Schema("x", (Migration(2, "a", ()),))


def test_write_transaction_commits_and_rolls_back(tmp_path: Path) -> None:
    conn = open_database(tmp_path / "s.sqlite", Schema("t", (Migration(1, "t", ("CREATE TABLE t (a)",)),)))
    try:
        with write_transaction(conn):
            conn.execute("INSERT INTO t VALUES (1)")
        with pytest.raises(RuntimeError), write_transaction(conn):
            conn.execute("INSERT INTO t VALUES (2)")
            raise RuntimeError("boom")
        assert conn.execute("SELECT a FROM t").fetchall() == [(1,)]
        assert not conn.in_transaction
        # nested: inner failure rolls back only the savepoint
        with write_transaction(conn):
            conn.execute("INSERT INTO t VALUES (3)")
            with pytest.raises(RuntimeError), write_transaction(conn):
                conn.execute("INSERT INTO t VALUES (4)")
                raise RuntimeError("inner")
        assert sorted(r[0] for r in conn.execute("SELECT a FROM t")) == [1, 3]
    finally:
        conn.close()


def test_sqlite_errors_become_storage_error_exit_6(tmp_path: Path) -> None:
    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(b"this is not a database file" * 100)
    with pytest.raises(StorageError) as info:
        open_database(junk, USER_STORE_SCHEMA)
    assert info.value.exit_code == 6
    assert isinstance(info.value, CiteProofError)
    assert StorageError.exit_code == 6
    assert StorageError.code == "storage"


def test_foreign_keys_are_enforced(user_conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        user_conn.execute(
            "INSERT INTO exchanges(exchange_id, request_fingerprint, provider, json, blob_sha256, stored_at) "
            "VALUES ('e', 'f', 'p', '{}', ?, 'x')",
            ("0" * 64,),
        )


def test_two_wal_connections_single_writer_no_deadlock(tmp_path: Path) -> None:
    """A reader is never blocked by the writer; a second writer waits (busy timeout) and then
    succeeds once the first commits: BEGIN IMMEDIATE takes the lock up front, so the
    read-then-upgrade deadlock of deferred transactions cannot happen."""
    path = tmp_path / "s.sqlite"
    schema = Schema("t", (Migration(1, "t", ("CREATE TABLE t (a INTEGER)",)),))
    factory = connection_factory(path, schema, busy_timeout_ms=10_000)
    a = factory()
    with write_transaction(a):
        a.execute("INSERT INTO t VALUES (0)")

    started = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    def writer_one() -> None:
        conn = factory()
        try:
            with write_transaction(conn):
                conn.execute("INSERT INTO t VALUES (1)")
                started.set()
                release.wait(5)
        except BaseException as err:  # pragma: no cover - reported below
            errors.append(err)
        finally:
            conn.close()

    t = threading.Thread(target=writer_one)
    t.start()
    assert started.wait(5)
    # Reader (WAL): sees the committed state, not blocked by the open write transaction.
    reader = factory()
    assert reader.execute("SELECT count(*) FROM t").fetchone()[0] == 1
    # Second writer: blocks until writer one commits, then succeeds.
    threading.Timer(0.3, release.set).start()
    b = factory()
    t0 = time.monotonic()
    with write_transaction(b):
        b.execute("INSERT INTO t VALUES (2)")
    waited = time.monotonic() - t0
    t.join(5)
    assert not errors
    assert waited >= 0.2
    assert sorted(r[0] for r in reader.execute("SELECT a FROM t")) == [0, 1, 2]
    for c in (a, b, reader):
        c.close()


def test_busy_writer_times_out_as_storage_error(tmp_path: Path) -> None:
    path = tmp_path / "s.sqlite"
    schema = Schema("t", (Migration(1, "t", ("CREATE TABLE t (a INTEGER)",)),))
    a = open_database(path, schema, busy_timeout_ms=50)
    b = open_database(path, schema, busy_timeout_ms=50)
    try:
        with write_transaction(a):
            a.execute("INSERT INTO t VALUES (1)")
            with pytest.raises(StorageError) as info, write_transaction(b):
                pass  # pragma: no cover
        assert info.value.exit_code == 6
        assert not b.in_transaction
    finally:
        a.close()
        b.close()


def test_default_paths(tmp_path: Path) -> None:
    assert (
        default_user_store_path({"XDG_CACHE_HOME": str(tmp_path)}) == tmp_path / "citeproof" / "store.sqlite"
    )
    home = tmp_path / "home"
    assert (
        default_user_store_path({}, home=home, system="linux")
        == home / ".cache" / "citeproof" / "store.sqlite"
    )
    # a relative XDG value is ignored (XDG base directory specification)
    assert default_user_store_path(
        {"XDG_CACHE_HOME": "rel"}, home=home, system="linux"
    ) == home / ".cache" / "citeproof" / ("store.sqlite")
    assert project_store_path(tmp_path) == tmp_path / ".citeproof" / "project.sqlite"
