"""SQLite ``DatasetIndex`` (``providers.base.DatasetIndex``) and the Retraction Watch CSV import.

The Retraction Watch database (``retraction_watch.csv``, research notes 02 section 5.4 and 07
section A.2) is downloaded only by the explicit ``citeproof data fetch retraction-watch``
command into the user cache. :func:`import_retraction_watch` indexes it into the user store
(ARCHITECTURE.md section 21):

* ``datasets`` row: name ``retraction_watch``, ``version`` (the HTTP ``etag`` when known,
  else ``sha256:<hex>``), the SHA-256 of the CSV bytes, the row count, ``fetched_at`` and
  the cached file path;
* ``rw_index``: one row per ``Record ID`` with the normalized ``OriginalPaperDOI`` /
  ``OriginalPaperPubMedID`` and the full row as canonical JSON (sorted ``(column, value)``
  pairs, raw CSV values);
* ``rw_keys``: every lookup key of a row, ``doi:<doi>`` and ``pmid:<pmid>`` for the original
  paper AND for the retraction notice (so a citation of a notice is found too). DOIs are
  lower-cased with resolver prefixes stripped; ``unavailable``/blank DOIs and ``0``/blank
  PMIDs are not keys; ``;``-separated lists give several keys.

The import replaces the previous index atomically (``BEGIN IMMEDIATE``).

:class:`SqliteDatasetIndex` answers ``lookup(dataset, key)`` with a
:class:`~citeproof.providers.base.DatasetAnswer`: the matching rows (sorted) plus a
:class:`~citeproof.model.snapshot.DatasetLookup` whose ``rows_sha256`` is the SHA-256 of the
rows' canonical JSON. Every answer is recorded into the optional sink (the run's snapshot
and/or the evidence store), so a replay answers from the recorded lookup. ``None`` means
the dataset is not installed (the provider reports ``UNAVAILABLE(disabled)``).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from citeproof.adapters.clock import Clock, SystemClock
from citeproof.adapters.storage.sqlite import format_ts, parse_ts, storage_errors, write_transaction
from citeproof.errors import StorageError
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import IdentifierType
from citeproof.model.identifiers import PATTERNS, Identifier
from citeproof.model.snapshot import DatasetLookup, dataset_fingerprint
from citeproof.providers.base import DatasetAnswer

__all__ = [
    "RETRACTION_WATCH",
    "RW_COLUMNS",
    "DatasetInfo",
    "DatasetSink",
    "SqliteDatasetIndex",
    "dataset_key",
    "import_retraction_watch",
    "import_retraction_watch_file",
    "normalize_rw_doi",
    "normalize_rw_pmid",
    "open_dataset_reader",
]

RETRACTION_WATCH = "retraction_watch"

#: Header of ``retraction_watch.csv`` (verified live, research note 07 section A.2). The file
#: ends every line with a comma, i.e. an unnamed empty last column, which is ignored.
RW_COLUMNS: tuple[str, ...] = (
    "Record ID",
    "Title",
    "Subject",
    "Institution",
    "Journal",
    "Publisher",
    "Country",
    "Author",
    "URLS",
    "ArticleType",
    "RetractionDate",
    "RetractionDOI",
    "RetractionPubMedID",
    "OriginalPaperDate",
    "OriginalPaperDOI",
    "OriginalPaperPubMedID",
    "RetractionNature",
    "Reason",
    "Paywalled",
    "Notes",
)
_DOI_COLUMNS = ("OriginalPaperDOI", "RetractionDOI")
_PMID_COLUMNS = ("OriginalPaperPubMedID", "RetractionPubMedID")
_REQUIRED = ("Record ID", *_DOI_COLUMNS, *_PMID_COLUMNS)

_DOI_RE = re.compile(PATTERNS[IdentifierType.DOI])
_PMID_RE = re.compile(PATTERNS[IdentifierType.PMID])
_DOI_PREFIXES = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi.org/",
    "doi:",
)
_KEY_TYPES = {"doi": _DOI_RE, "pmid": _PMID_RE}


class DatasetSink(Protocol):
    """Where answered lookups are recorded (``snapshot.recorder.SnapshotSink`` subset)."""

    def record_dataset(self, lookup: DatasetLookup, rows_blob: bytes) -> None: ...


@dataclass(frozen=True)
class DatasetInfo:
    name: str
    version: str
    sha256: str
    row_count: int
    fetched_at: datetime
    path: str | None

    @property
    def version_string(self) -> str:
        """``version@sha256`` as recorded in ``SoftwareVersions.datasets``."""
        return f"{self.version}@{self.sha256}"


def normalize_rw_doi(raw: str) -> str | None:
    v = raw.strip().lower()
    for prefix in _DOI_PREFIXES:
        if v.startswith(prefix):
            v = v[len(prefix) :].strip()
            break
    return v if _DOI_RE.fullmatch(v) else None


def normalize_rw_pmid(raw: str) -> str | None:
    v = raw.strip()
    if not v.isascii() or not v.isdigit():
        return None
    v = v.lstrip("0")
    return v if _PMID_RE.fullmatch(v) else None


def dataset_key(identifier: Identifier) -> str | None:
    """The lookup key for an identifier (``doi:<doi>`` / ``pmid:<pmid>``); None if not indexed."""
    if identifier.type in (IdentifierType.DOI, IdentifierType.PMID):
        return f"{identifier.type.value}:{identifier.value}"
    return None


def _check_key(key: str) -> None:
    kind, sep, value = key.partition(":")
    pattern = _KEY_TYPES.get(kind)
    if not sep or pattern is None or not pattern.fullmatch(value):
        raise ValueError(f"dataset key must be 'doi:<canonical doi>' or 'pmid:<pmid>', got {key!r}")


def _split(value: str) -> Iterator[str]:
    for part in value.split(";"):
        if part.strip():
            yield part


def _row_keys(row: dict[str, str]) -> set[str]:
    keys: set[str] = set()
    for col in _DOI_COLUMNS:
        for part in _split(row.get(col, "")):
            doi = normalize_rw_doi(part)
            if doi is not None:
                keys.add(f"doi:{doi}")
    for col in _PMID_COLUMNS:
        for part in _split(row.get(col, "")):
            pmid = normalize_rw_pmid(part)
            if pmid is not None:
                keys.add(f"pmid:{pmid}")
    return keys


def _first(value: str) -> str | None:
    return next(iter(_split(value)), None)


def _parse_csv(data: bytes) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as err:
        raise StorageError(f"Retraction Watch CSV is not UTF-8 (byte {err.start})") from err
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader)
    except StopIteration:
        raise StorageError("Retraction Watch CSV is empty") from None
    except csv.Error as err:
        raise StorageError(f"Retraction Watch CSV header is malformed: {err}") from err
    names = [h.strip() for h in header]
    while names and names[-1] == "":
        names.pop()
    if "" in names or len(set(names)) != len(names):
        raise StorageError("Retraction Watch CSV header has empty or duplicate column names")
    missing = [c for c in _REQUIRED if c not in names]
    if missing:
        raise StorageError("not a Retraction Watch CSV: missing columns " + ", ".join(missing))
    rows: list[dict[str, str]] = []
    try:
        for line_no, raw in enumerate(reader, start=2):
            if not any(cell.strip() for cell in raw):
                continue
            extra = raw[len(names) :]
            if any(cell.strip() for cell in extra):
                raise StorageError(f"Retraction Watch CSV row {line_no} has more fields than the header")
            cells = raw[: len(names)] + [""] * (len(names) - len(raw))
            rows.append(dict(zip(names, cells, strict=True)))
    except csv.Error as err:
        raise StorageError(f"Retraction Watch CSV is malformed: {err}") from err
    return tuple(names), rows


def import_retraction_watch(
    conn: sqlite3.Connection,
    data: bytes,
    *,
    fetched_at: datetime,
    etag: str | None = None,
    path: str | None = None,
) -> DatasetInfo:
    """Index the Retraction Watch CSV bytes into ``rw_index``/``rw_keys`` (replacing the old index)."""
    sha = hashlib.sha256(data).hexdigest()
    version = etag.strip() if etag and etag.strip() else f"sha256:{sha}"
    _, rows = _parse_csv(data)
    index_rows: list[tuple[str, str | None, str | None, str]] = []
    key_rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        record_id = row["Record ID"].strip()
        if not record_id:
            raise StorageError("Retraction Watch CSV has a row without a Record ID")
        if record_id in seen:
            raise StorageError(f"Retraction Watch CSV has a duplicate Record ID {record_id}")
        seen.add(record_id)
        doi_raw = _first(row["OriginalPaperDOI"])
        pmid_raw = _first(row["OriginalPaperPubMedID"])
        pairs = sorted(row.items())
        index_rows.append(
            (
                record_id,
                None if doi_raw is None else normalize_rw_doi(doi_raw),
                None if pmid_raw is None else normalize_rw_pmid(pmid_raw),
                canonical_dumps([list(p) for p in pairs]).decode("utf-8"),
            )
        )
        key_rows.extend((k, record_id) for k in sorted(_row_keys(row)))
    info = DatasetInfo(
        name=RETRACTION_WATCH,
        version=version,
        sha256=sha,
        row_count=len(index_rows),
        fetched_at=parse_ts(format_ts(fetched_at)),
        path=path,
    )
    with write_transaction(conn), storage_errors("index Retraction Watch"):
        conn.execute("DELETE FROM rw_keys")
        conn.execute("DELETE FROM rw_index")
        conn.executemany(
            "INSERT INTO rw_index(record_id, doi, pmid, row_json) VALUES (?, ?, ?, ?)", index_rows
        )
        conn.executemany("INSERT INTO rw_keys(key, record_id) VALUES (?, ?)", key_rows)
        conn.execute(
            "INSERT INTO datasets(name, version, sha256, row_count, fetched_at, "
            "path) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET version = excluded.version, sha256 = excluded.sha256, "
            "row_count = excluded.row_count, fetched_at = excluded.fetched_at, path = excluded.path",
            (info.name, info.version, info.sha256, info.row_count, format_ts(info.fetched_at), info.path),
        )
    return info


def import_retraction_watch_file(
    conn: sqlite3.Connection, path: Path, *, fetched_at: datetime, etag: str | None = None
) -> DatasetInfo:
    """:func:`import_retraction_watch` for a downloaded file (its path is recorded)."""
    try:
        data = path.read_bytes()
    except OSError as err:
        raise StorageError(f"cannot read Retraction Watch CSV {path}: {err.strerror}") from err
    return import_retraction_watch(conn, data, fetched_at=fetched_at, etag=etag, path=str(path))


def open_dataset_reader(path: Path) -> sqlite3.Connection | None:
    """A read-only connection to the installed datasets of another user store (``None`` when
    that store does not exist or has no dataset table). Nothing is ever written through it."""
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=True)
    except sqlite3.Error:
        return None
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA trusted_schema = OFF")
        found = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name IN ('datasets', 'rw_index', 'rw_keys')"
        ).fetchall()
    except sqlite3.Error:
        conn.close()
        return None
    if len(found) != 3:
        conn.close()
        return None
    return conn


class SqliteDatasetIndex:
    """``DatasetIndex`` over the user store; records every answered lookup into ``sink``."""

    def __init__(
        self, conn: sqlite3.Connection, *, clock: Clock | None = None, sink: DatasetSink | None = None
    ) -> None:
        self.conn = conn
        self._clock: Clock = clock if clock is not None else SystemClock()
        self._sink = sink

    def info(self, dataset: str) -> DatasetInfo | None:
        with storage_errors("read dataset"):
            row = self.conn.execute(
                "SELECT name, version, sha256, row_count, fetched_at, path FROM datasets WHERE name = ?",
                (dataset,),
            ).fetchone()
        if row is None:
            return None
        name, version, sha, count, fetched, path = row
        return DatasetInfo(str(name), str(version), str(sha), int(count), parse_ts(str(fetched)), path)

    def installed(self) -> tuple[DatasetInfo, ...]:
        with storage_errors("list datasets"):
            names = [str(r[0]) for r in self.conn.execute("SELECT name FROM datasets ORDER BY name")]
        out = []
        for n in names:
            i = self.info(n)
            if i is not None:
                out.append(i)
        return tuple(out)

    def versions(self) -> dict[str, str]:
        """name -> ``version@sha256`` (for ``SoftwareVersions.datasets``)."""
        return {i.name: i.version_string for i in self.installed()}

    def lookup(self, dataset: str, key: str) -> DatasetAnswer | None:
        if dataset != RETRACTION_WATCH:
            return None
        info = self.info(dataset)
        if info is None:
            return None
        _check_key(key)
        with storage_errors("Retraction Watch lookup"):
            texts = [
                str(r[0])
                for r in self.conn.execute(
                    "SELECT i.row_json FROM rw_keys k JOIN rw_index i ON i.record_id = k.record_id "
                    "WHERE k.key = ? ORDER BY i.record_id",
                    (key,),
                )
            ]
        rows = sorted(tuple((str(c), str(v)) for c, v in json.loads(t)) for t in texts)
        rows_blob = canonical_dumps([[list(p) for p in r] for r in rows])
        lookup = DatasetLookup.build(
            fingerprint=dataset_fingerprint(dataset, info.version, key),
            dataset=dataset,
            dataset_version=info.version,
            dataset_sha256=info.sha256,
            key=key,
            row_count=len(rows),
            rows_sha256=sha256_hex(rows_blob),
            retrieved_at=self._clock.now(),
        )
        if self._sink is not None:
            self._sink.record_dataset(lookup, rows_blob)
        return DatasetAnswer(lookup=lookup, rows=tuple(rows))
