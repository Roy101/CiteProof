"""Connection management (WAL, foreign keys, busy timeout), schema versioning and migrations.

ARCHITECTURE.md section 21. Every CiteProof database is opened through :func:`connect`:

* ``journal_mode=WAL`` (required; a file system that cannot do WAL is a :class:`StorageError`),
  ``foreign_keys=ON``, ``busy_timeout`` and ``synchronous=NORMAL``;
* autocommit mode at the driver level (``isolation_level=None``): every write goes through
  :func:`write_transaction`, which issues ``BEGIN IMMEDIATE`` so the writer takes the write
  lock up front and a second writer waits (busy timeout) instead of failing half-way;
* schemas are versioned with ``PRAGMA user_version``. :func:`migrate` applies the missing
  :class:`Migration` steps of a :class:`Schema` in one ``BEGIN IMMEDIATE`` transaction and
  refuses a database written by a newer CiteProof.

Every ``sqlite3.Error`` that escapes this package is translated into
:class:`~citeproof.errors.StorageError` (CLI exit code 6) by :func:`storage_errors`.
Integrity failures of content-addressed data are :class:`~citeproof.errors.IntegrityError`.

Store classes take a :data:`ConnectionFactory` (or a connection) so a later multi-threaded
design (one connection per thread) does not change their interfaces.
"""

from __future__ import annotations

import hashlib
import sqlite3
import zlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from citeproof.adapters.platform import SystemName, current_system
from citeproof.config.userdirs import user_dirs
from citeproof.errors import IntegrityError, StorageError

__all__ = [
    "DEFAULT_BUSY_TIMEOUT_MS",
    "PROJECT_STORE_SCHEMA",
    "USER_STORE_SCHEMA",
    "ZLIB_LEVEL",
    "ConnectionFactory",
    "Migration",
    "Schema",
    "connect",
    "connection_factory",
    "default_user_store_path",
    "format_ts",
    "get_blob",
    "has_blob",
    "migrate",
    "open_database",
    "parse_ts",
    "project_store_path",
    "put_blob",
    "storage_errors",
    "user_version",
    "write_transaction",
]

DEFAULT_BUSY_TIMEOUT_MS = 5000

#: Returns a NEW connection, already configured and migrated.
ConnectionFactory = Callable[[], sqlite3.Connection]

_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

#: Fixed zlib level for stored blobs (storage detail; ids hash the UNcompressed bytes).
ZLIB_LEVEL = 6


@dataclass(frozen=True)
class Migration:
    """One schema step: after it the database has ``PRAGMA user_version = version``."""

    version: int
    name: str
    statements: tuple[str, ...]


@dataclass(frozen=True)
class Schema:
    """An ordered list of migrations (versions 1..N, contiguous)."""

    name: str
    migrations: tuple[Migration, ...]

    def __post_init__(self) -> None:
        versions = [m.version for m in self.migrations]
        if versions != list(range(1, len(versions) + 1)):
            raise ValueError(f"schema {self.name}: migration versions must be 1..N, got {versions}")

    @property
    def latest(self) -> int:
        return len(self.migrations)


@contextmanager
def storage_errors(operation: str) -> Iterator[None]:
    """Translate ``sqlite3.Error`` into :class:`StorageError` (exit 6). CiteProof errors pass."""
    try:
        yield
    except sqlite3.Error as err:
        raise StorageError(f"{operation}: {type(err).__name__}: {err}") from err


def format_ts(value: datetime) -> str:
    """Fixed-width UTC timestamp text (lexical order == time order)."""
    if value.tzinfo is None:
        raise ValueError("timestamps stored in SQLite must be timezone-aware")
    return value.astimezone(UTC).strftime(_TS_FORMAT)


def parse_ts(value: str) -> datetime:
    try:
        return datetime.strptime(value, _TS_FORMAT).replace(tzinfo=UTC)
    except ValueError as err:
        raise IntegrityError(f"stored timestamp {value!r} is malformed") from err


def connect(
    path: str | Path,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    create_dirs: bool = True,
) -> sqlite3.Connection:
    """Open a configured connection (WAL, foreign keys, busy timeout, autocommit driver mode).

    ``path`` may be ``":memory:"`` (tests only; WAL is not available there).
    """
    if busy_timeout_ms < 0:
        raise ValueError("busy_timeout_ms must be >= 0")
    memory = str(path) == ":memory:"
    with storage_errors(f"open {path}"):
        if not memory:
            p = Path(path)
            if create_dirs:
                try:
                    p.parent.mkdir(parents=True, exist_ok=True)
                except OSError as err:
                    raise StorageError(f"cannot create database directory {p.parent}: {err}") from err
        conn = sqlite3.connect(
            str(path), timeout=busy_timeout_ms / 1000.0, isolation_level=None, check_same_thread=True
        )
        try:
            conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA trusted_schema = OFF")
            if not memory:
                row = conn.execute("PRAGMA journal_mode = WAL").fetchone()
                if row is None or str(row[0]).lower() != "wal":
                    raise StorageError(f"{path}: SQLite WAL mode is not available on this file system")
            conn.execute("PRAGMA synchronous = NORMAL")
            fk = conn.execute("PRAGMA foreign_keys").fetchone()
            if fk is None or fk[0] != 1:
                raise StorageError(f"{path}: SQLite foreign key enforcement is not available")
        except BaseException:
            conn.close()
            raise
    return conn


def user_version(conn: sqlite3.Connection) -> int:
    with storage_errors("read user_version"):
        row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row is not None else 0


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """``BEGIN IMMEDIATE`` ... ``COMMIT`` (``ROLLBACK`` on any exception).

    Nested use runs in a ``SAVEPOINT`` inside the outer transaction, so store methods that
    write can be composed into one atomic unit by the caller.
    """
    with storage_errors("write transaction"):
        nested = conn.in_transaction
        if nested:
            conn.execute("SAVEPOINT citeproof_nested")
        else:
            conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        with storage_errors("rollback"):
            if nested:
                conn.execute("ROLLBACK TO SAVEPOINT citeproof_nested")
                conn.execute("RELEASE SAVEPOINT citeproof_nested")
            elif conn.in_transaction:
                conn.execute("ROLLBACK")
        raise
    else:
        try:
            with storage_errors("commit"):
                if nested:
                    conn.execute("RELEASE SAVEPOINT citeproof_nested")
                else:
                    conn.execute("COMMIT")
        except StorageError:
            if not nested and conn.in_transaction:
                with storage_errors("rollback"):
                    conn.execute("ROLLBACK")
            raise


def migrate(conn: sqlite3.Connection, schema: Schema) -> int:
    """Bring ``conn`` to ``schema.latest``; returns the version. Refuses newer databases.

    An up-to-date database is detected without taking the write lock, so opening a
    connection never waits for (or blocks) a running writer.
    """
    current = user_version(conn)
    if current == schema.latest:
        return current
    with write_transaction(conn), storage_errors(f"migrate {schema.name}"):
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current > schema.latest:
            raise StorageError(
                f"{schema.name} database has schema version {current}, newer than this CiteProof "
                f"supports ({schema.latest}); upgrade CiteProof or use another store"
            )
        for m in schema.migrations[current:]:
            for statement in m.statements:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {int(m.version)}")
    return max(current, schema.latest)


def open_database(
    path: str | Path, schema: Schema, *, busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS
) -> sqlite3.Connection:
    """:func:`connect` + :func:`migrate`."""
    conn = connect(path, busy_timeout_ms=busy_timeout_ms)
    try:
        migrate(conn, schema)
    except BaseException:
        conn.close()
        raise
    return conn


def connection_factory(
    path: str | Path, schema: Schema, *, busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS
) -> ConnectionFactory:
    """A factory of configured, migrated connections to one database file."""

    def factory() -> sqlite3.Connection:
        return open_database(path, schema, busy_timeout_ms=busy_timeout_ms)

    return factory


def put_blob(
    conn: sqlite3.Connection,
    data: bytes,
    *,
    stored_at: datetime,
    media_type: str | None = None,
    expected_sha256: str | None = None,
) -> str:
    """Store ``data`` content-addressed (zlib) in the ``blobs`` table; idempotent.

    ``expected_sha256`` (from a record or bundle) is verified first: a mismatch is an
    :class:`IntegrityError` and nothing is written.
    """
    sha = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None and sha != expected_sha256:
        raise IntegrityError(f"blob hash mismatch: content is {sha}, expected {expected_sha256}")
    with write_transaction(conn), storage_errors("store blob"):
        conn.execute(
            "INSERT OR IGNORE INTO blobs(sha256, size, media_type, zdata, stored_at) VALUES (?, ?, ?, ?, ?)",
            (sha, len(data), media_type, zlib.compress(data, ZLIB_LEVEL), format_ts(stored_at)),
        )
    return sha


def has_blob(conn: sqlite3.Connection, sha256: str) -> bool:
    with storage_errors("look up blob"):
        return conn.execute("SELECT 1 FROM blobs WHERE sha256 = ?", (sha256,)).fetchone() is not None


def get_blob(conn: sqlite3.Connection, sha256: str) -> bytes:
    """The blob's bytes, verified against its id. Missing or tampered: :class:`IntegrityError`."""
    with storage_errors("read blob"):
        row = conn.execute("SELECT size, zdata FROM blobs WHERE sha256 = ?", (sha256,)).fetchone()
    if row is None:
        raise IntegrityError(f"blob {sha256} is missing from the store")
    try:
        data = zlib.decompress(bytes(row[1]))
    except zlib.error as err:
        raise IntegrityError(f"blob {sha256} is corrupt (zlib: {err})") from err
    if len(data) != int(row[0]) or hashlib.sha256(data).hexdigest() != sha256:
        raise IntegrityError(f"blob {sha256} does not match its hash (tampered or corrupt)")
    return data


def default_user_store_path(
    environ: Mapping[str, str], home: Path | None = None, *, system: SystemName | None = None
) -> Path:
    """``store.sqlite`` in the per-user cache directory: an absolute ``$XDG_CACHE_HOME`` on
    every system, else ``~/.cache/citeproof`` (Linux), ``~/Library/Caches/citeproof`` (macOS)
    or ``%LOCALAPPDATA%\\citeproof\\Cache`` (Windows). ``home`` replaces the home directory
    (default: ``HOME``/``USERPROFILE``, then :meth:`Path.home`); ``system`` the running one."""
    target = current_system() if system is None else system
    if home is not None:
        environ = {k: v for k, v in environ.items() if k not in ("HOME", "USERPROFILE")}
    found = user_dirs(environ, target, home if home is not None else _home()).store_file
    if found is None:
        raise StorageError("there is no place for the user store: no home directory is known")
    return found


def _home() -> Path | None:
    try:
        return Path.home()
    except RuntimeError:
        return None


def project_store_path(project_root: Path) -> Path:
    """``<project>/.citeproof/project.sqlite``."""
    return project_root / ".citeproof" / "project.sqlite"


# ---------------------------------------------------------------------------------------------
# Schemas (ARCHITECTURE.md section 21). Append new Migration steps; never edit a released one.
# ---------------------------------------------------------------------------------------------

USER_STORE_SCHEMA = Schema(
    name="user store",
    migrations=(
        Migration(
            version=1,
            name="evidence, cache, snapshots, datasets",
            statements=(
                """CREATE TABLE blobs (
                    sha256 TEXT PRIMARY KEY CHECK (length(sha256) = 64),
                    size INTEGER NOT NULL CHECK (size >= 0),
                    media_type TEXT,
                    zdata BLOB NOT NULL,
                    stored_at TEXT NOT NULL
                ) WITHOUT ROWID""",
                """CREATE TABLE exchanges (
                    exchange_id TEXT PRIMARY KEY,
                    request_fingerprint TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    json TEXT NOT NULL,
                    blob_sha256 TEXT REFERENCES blobs(sha256),
                    stored_at TEXT NOT NULL
                ) WITHOUT ROWID""",
                "CREATE INDEX exchanges_by_fingerprint ON exchanges(request_fingerprint)",
                "CREATE INDEX exchanges_by_blob ON exchanges(blob_sha256)",
                """CREATE TABLE evidence (
                    evidence_id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    exchange_id TEXT REFERENCES exchanges(exchange_id),
                    json TEXT NOT NULL,
                    first_seen TEXT NOT NULL
                ) WITHOUT ROWID""",
                "CREATE INDEX evidence_by_exchange ON evidence(exchange_id)",
                """CREATE TABLE http_cache (
                    fingerprint TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    exchange_id TEXT NOT NULL REFERENCES exchanges(exchange_id),
                    category TEXT NOT NULL CHECK (category IN ('metadata', 'retraction', 'negative')),
                    stored_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    parent_exchange_id TEXT REFERENCES exchanges(exchange_id)
                ) WITHOUT ROWID""",
                "CREATE INDEX http_cache_by_exchange ON http_cache(exchange_id)",
                "CREATE INDEX http_cache_by_parent ON http_cache(parent_exchange_id)",
                """CREATE TABLE dataset_lookups (
                    lookup_id TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    json TEXT NOT NULL,
                    rows_blob_sha256 TEXT NOT NULL REFERENCES blobs(sha256),
                    stored_at TEXT NOT NULL
                ) WITHOUT ROWID""",
                "CREATE INDEX dataset_lookups_by_blob ON dataset_lookups(rows_blob_sha256)",
                """CREATE TABLE render_runs (
                    run_id TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    json TEXT NOT NULL,
                    stored_at TEXT NOT NULL
                ) WITHOUT ROWID""",
                """CREATE TABLE render_outputs (
                    run_id TEXT NOT NULL REFERENCES render_runs(run_id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    blob_sha256 TEXT NOT NULL REFERENCES blobs(sha256),
                    PRIMARY KEY (run_id, name)
                ) WITHOUT ROWID""",
                "CREATE INDEX render_outputs_by_blob ON render_outputs(blob_sha256)",
                """CREATE TABLE snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    as_of_date TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    manifest_json TEXT NOT NULL,
                    pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1))
                ) WITHOUT ROWID""",
                """CREATE TABLE snapshot_entries (
                    snapshot_id TEXT NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE CASCADE,
                    kind TEXT NOT NULL CHECK (kind IN ('http', 'dataset', 'render')),
                    fingerprint TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    PRIMARY KEY (snapshot_id, kind, fingerprint)
                ) WITHOUT ROWID""",
                "CREATE INDEX snapshot_entries_by_record ON snapshot_entries(record_id)",
                """CREATE TABLE datasets (
                    name TEXT PRIMARY KEY,
                    version TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    fetched_at TEXT NOT NULL,
                    path TEXT
                ) WITHOUT ROWID""",
                """CREATE TABLE rw_index (
                    record_id TEXT PRIMARY KEY,
                    doi TEXT,
                    pmid TEXT,
                    row_json TEXT NOT NULL
                ) WITHOUT ROWID""",
                "CREATE INDEX rw_index_by_doi ON rw_index(doi)",
                "CREATE INDEX rw_index_by_pmid ON rw_index(pmid)",
                """CREATE TABLE rw_keys (
                    key TEXT NOT NULL,
                    record_id TEXT NOT NULL REFERENCES rw_index(record_id) ON DELETE CASCADE,
                    PRIMARY KEY (key, record_id)
                ) WITHOUT ROWID""",
                "CREATE INDEX rw_keys_by_record ON rw_keys(record_id)",
            ),
        ),
        Migration(
            version=2,
            name="provider daily request counts",
            statements=(
                """CREATE TABLE provider_daily_requests (
                    provider TEXT NOT NULL,
                    day TEXT NOT NULL CHECK (length(day) = 10),
                    requests INTEGER NOT NULL CHECK (requests >= 0),
                    PRIMARY KEY (provider, day)
                ) WITHOUT ROWID""",
            ),
        ),
        Migration(
            version=3,
            name="provider budgets seen spent",
            statements=(
                """CREATE TABLE provider_budget_spent (
                    provider TEXT NOT NULL,
                    scope TEXT NOT NULL CHECK (scope IN ('all', 'list')),
                    day TEXT NOT NULL CHECK (length(day) = 10),
                    PRIMARY KEY (provider, scope, day)
                ) WITHOUT ROWID""",
            ),
        ),
    ),
)

PROJECT_STORE_SCHEMA = Schema(
    name="project store",
    migrations=(
        Migration(
            version=1,
            name="projects, inputs, runs, approvals, suppressions, baselines, rule_config",
            statements=(
                """CREATE TABLE projects (
                    project_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    root TEXT NOT NULL
                ) WITHOUT ROWID""",
                """CREATE TABLE blobs (
                    sha256 TEXT PRIMARY KEY CHECK (length(sha256) = 64),
                    size INTEGER NOT NULL CHECK (size >= 0),
                    media_type TEXT,
                    zdata BLOB NOT NULL,
                    stored_at TEXT NOT NULL
                ) WITHOUT ROWID""",
                """CREATE TABLE inputs (
                    artifact_id TEXT PRIMARY KEY,
                    path TEXT NOT NULL,
                    format TEXT NOT NULL,
                    role TEXT NOT NULL,
                    size INTEGER NOT NULL CHECK (size >= 0),
                    encoding TEXT,
                    added_at TEXT NOT NULL
                ) WITHOUT ROWID""",
                """CREATE TABLE runs (
                    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    command TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    rules_hash TEXT NOT NULL,
                    state_json TEXT,
                    snapshot_id TEXT,
                    as_of_date TEXT NOT NULL,
                    result_hash TEXT,
                    manifest_json TEXT,
                    report_blob_sha256 TEXT REFERENCES blobs(sha256),
                    status TEXT NOT NULL CHECK (status IN ('running', 'finished', 'failed')),
                    started_at TEXT NOT NULL,
                    finished_at TEXT
                )""",
                """CREATE TABLE approvals (
                    correction_id TEXT PRIMARY KEY,
                    logical_key TEXT NOT NULL,
                    diffs_json TEXT NOT NULL,
                    state TEXT NOT NULL,
                    note TEXT,
                    decided_by TEXT,
                    decided_at TEXT NOT NULL,
                    evidence_id TEXT
                ) WITHOUT ROWID""",
                """CREATE TABLE suppressions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    rule_id TEXT NOT NULL,
                    identity TEXT NOT NULL,
                    value TEXT,
                    justification TEXT NOT NULL CHECK (length(justification) > 0),
                    status TEXT NOT NULL,
                    author TEXT,
                    created TEXT,
                    expires TEXT,
                    record_json TEXT NOT NULL
                )""",
                "CREATE UNIQUE INDEX suppressions_unique ON suppressions(rule_id, "
                "identity, ifnull(value, ''))",
                """CREATE TABLE baselines (
                    baseline_id TEXT PRIMARY KEY,
                    run_id INTEGER REFERENCES runs(run_id),
                    json TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
                    created_at TEXT NOT NULL
                ) WITHOUT ROWID""",
                "CREATE UNIQUE INDEX baselines_one_active ON baselines(active) WHERE active = 1",
                """CREATE TABLE rule_config (
                    rule_id TEXT PRIMARY KEY,
                    severity TEXT,
                    disabled INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1))
                ) WITHOUT ROWID""",
            ),
        ),
    ),
)
