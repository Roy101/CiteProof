"""Fixtures for the storage integration tests: real SQLite files under ``tmp_path``."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.sqlite import PROJECT_STORE_SCHEMA, USER_STORE_SCHEMA, open_database

T0 = datetime(2026, 12, 11, 9, 30, tzinfo=UTC)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(T0)


@pytest.fixture
def user_db_path(tmp_path: Path) -> Path:
    return tmp_path / "cache" / "citeproof" / "store.sqlite"


@pytest.fixture
def user_conn(user_db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = open_database(user_db_path, USER_STORE_SCHEMA)
    yield conn
    conn.close()


@pytest.fixture
def project_conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = open_database(tmp_path / "proj" / ".citeproof" / "project.sqlite", PROJECT_STORE_SCHEMA)
    yield conn
    conn.close()
