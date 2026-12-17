"""BrowserStore: the in-memory user store saved to and restored from an image."""

from __future__ import annotations

import pytest

from citeproof.adapters.browser import storage
from citeproof.adapters.browser.storage import BrowserStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, user_version
from citeproof.errors import StorageError


def _tables(store: BrowserStore) -> list[str]:
    rows = store.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()
    return [str(r[0]) for r in rows]


def test_new_store_has_the_user_schema() -> None:
    with BrowserStore.open() as store:
        assert user_version(store.conn) == USER_STORE_SCHEMA.latest
        assert _tables(store)


def test_image_round_trip_keeps_the_data() -> None:
    with BrowserStore.open() as store:
        store.conn.execute("CREATE TABLE IF NOT EXISTS probe_roundtrip (v TEXT)")
        store.conn.execute("INSERT INTO probe_roundtrip VALUES ('kept')")
        store.conn.commit()
        image = store.image()
        tables = _tables(store)
    assert image.startswith(b"SQLite format 3\x00")
    with BrowserStore.open(image) as again:
        assert _tables(again) == tables
        assert again.conn.execute("SELECT v FROM probe_roundtrip").fetchall() == [("kept",)]
        assert again.image() == image


def test_empty_image_means_new_store() -> None:
    with BrowserStore.open(b"") as store:
        assert user_version(store.conn) == USER_STORE_SCHEMA.latest


def test_foreign_data_is_refused() -> None:
    with pytest.raises(StorageError, match="not a CiteProof store"):
        BrowserStore.open(b"PK\x03\x04 not a database")


def test_damaged_image_is_refused() -> None:
    with BrowserStore.open() as store:
        image = bytearray(store.image())
    image[100:4096] = b"\xff" * (4096 - 100)
    with pytest.raises(StorageError):
        BrowserStore.open(bytes(image))


def test_oversized_image_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with BrowserStore.open() as store:
        image = store.image()
    monkeypatch.setattr(storage, "MAX_IMAGE_BYTES", len(image) - 1)
    with pytest.raises(StorageError, match="larger"):
        BrowserStore.open(image)


def test_newer_schema_is_refused() -> None:
    with BrowserStore.open() as store:
        store.conn.execute(f"PRAGMA user_version = {USER_STORE_SCHEMA.latest + 1}")
        image = store.image()
    with pytest.raises(StorageError, match="newer"):
        BrowserStore.open(image)


def test_closed_store_and_open_transaction() -> None:
    store = BrowserStore.open()
    store.conn.execute("BEGIN")
    store.conn.execute("CREATE TABLE probe_tx (v INTEGER)")
    with pytest.raises(StorageError, match="middle of a write"):
        store.image()
    store.conn.rollback()
    store.close()
    store.close()  # closing twice is harmless
    with pytest.raises(StorageError, match="closed"):
        _ = store.conn
