"""BrowserStore: the user store of the browser edition.

The native editions keep the user store (response cache, evidence, recorded snapshots) in an
SQLite file in WAL mode. A browser has no such file system, so the browser edition keeps the
same database, with the same schema and the same store classes on top, in memory, and the
page saves its image in IndexedDB after a run and hands it back on the next visit:

* :meth:`BrowserStore.open` builds the in-memory database from a saved image (or empty),
  checks it (``PRAGMA integrity_check``, schema version) and brings it to the current schema;
* :meth:`BrowserStore.image` returns the bytes to save (``sqlite3.Connection.serialize``).

An image that is not a CiteProof user store raises :class:`~citeproof.errors.StorageError`
(the page then offers to clear the stored data); one written by a newer CiteProof is refused
the same way, as in the native editions.
"""

from __future__ import annotations

import sqlite3
from types import TracebackType
from typing import Final

from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, connect, migrate, storage_errors
from citeproof.errors import StorageError

__all__ = ["MAX_IMAGE_BYTES", "BrowserStore"]

#: Largest store image accepted from the page (a cache that grew past it is started afresh).
MAX_IMAGE_BYTES: Final = 512 * 1024 * 1024
_SQLITE_MAGIC: Final = b"SQLite format 3\x00"


class BrowserStore:
    """An in-memory user store that can be saved as an image and restored from one."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn: sqlite3.Connection | None = conn

    @classmethod
    def open(cls, image: bytes | None = None) -> BrowserStore:
        """The store from a saved ``image`` (``None`` or empty: a new, empty store)."""
        conn = connect(":memory:")
        try:
            if image:
                cls._restore(conn, image)
            migrate(conn, USER_STORE_SCHEMA)
        except BaseException:
            conn.close()
            raise
        return cls(conn)

    @staticmethod
    def _restore(conn: sqlite3.Connection, image: bytes) -> None:
        if len(image) > MAX_IMAGE_BYTES:
            raise StorageError(f"the saved data is larger than {MAX_IMAGE_BYTES} bytes")
        if not image.startswith(_SQLITE_MAGIC):
            raise StorageError("the saved data is not a CiteProof store")
        with storage_errors("restore the saved data"):
            conn.deserialize(image)
            conn.execute("PRAGMA foreign_keys = ON")
            row = conn.execute("PRAGMA integrity_check").fetchone()
        if row is None or str(row[0]).lower() != "ok":
            raise StorageError("the saved data is damaged")

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise StorageError("the store is closed")
        return self._conn

    def image(self) -> bytes:
        """The database as bytes, for the page to keep in IndexedDB."""
        conn = self.conn
        if conn.in_transaction:
            raise StorageError("the store is in the middle of a write")
        with storage_errors("save the store"):
            return bytes(conn.serialize())

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> BrowserStore:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()
