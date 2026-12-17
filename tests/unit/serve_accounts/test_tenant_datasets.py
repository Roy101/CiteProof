"""Runs of a person on a shared server read the datasets the server's owner installed.

Each person keeps evidence and caches in their own user store, but the Retraction Watch index
is installed once (``citeproof data fetch``) into the server's user store. A run reads it
through a read-only connection and never writes to the server's store.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.dataset_index import (
    RETRACTION_WATCH,
    SqliteDatasetIndex,
    import_retraction_watch,
    open_dataset_reader,
)
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.model.enums import RunMode
from citeproof.pipeline.service_impl import RunEnvironment, RunRequest, execute_run
from tests.unit.providers_retraction_watch.helpers import csv_bytes, row

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
BIB = (
    b"@article{a,\n  title = {A Title},\n  author = {Doe, Jane},\n  year = {2020},\n  doi = {10.5555/x1}\n}\n"
)


def _operator_store(path: Path) -> str:
    conn = open_database(path, USER_STORE_SCHEMA)
    try:
        info = import_retraction_watch(
            conn, csv_bytes([row(**{"Record ID": "1", "OriginalPaperDOI": "10.5555/X1"})]), fetched_at=T0
        )
    finally:
        conn.close()
    return info.version_string


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_reader_is_read_only(tmp_path: Path) -> None:
    store = tmp_path / "server.sqlite"
    version = _operator_store(store)
    conn = open_dataset_reader(store)
    assert conn is not None
    try:
        assert SqliteDatasetIndex(conn).versions() == {RETRACTION_WATCH: version}
        with pytest.raises(sqlite3.Error):
            conn.execute("DELETE FROM datasets")
    finally:
        conn.close()
    assert open_dataset_reader(tmp_path / "missing.sqlite") is None
    empty = tmp_path / "empty.sqlite"
    sqlite3.connect(empty).close()
    assert open_dataset_reader(empty) is None


def test_a_person_run_reads_the_servers_datasets(tmp_path: Path) -> None:
    server = tmp_path / "server.sqlite"
    version = _operator_store(server)
    before = _digest(server)
    project = tmp_path / "project"
    project.mkdir()
    (project / "refs.bib").write_bytes(BIB)
    clock = FakeClock(T0)
    request = RunRequest(
        project_root=project,
        paths=("refs.bib",),
        config=CiteProofConfig(),
        options=RunOptions(command="check", mode=RunMode.OFFLINE, dry_run=True),
    )
    own = tmp_path / "person" / "user.sqlite"
    shared = execute_run(
        request, RunEnvironment(clock=clock, sleeper=clock, user_store=own, dataset_store=server)
    )
    assert shared.outcome.wiring.dataset_versions == {RETRACTION_WATCH: version}
    assert own.is_file() and _digest(server) == before
    # without the server's store, the person's own (empty) store has no datasets
    alone = execute_run(request, RunEnvironment(clock=clock, sleeper=clock, user_store=tmp_path / "x.sqlite"))
    assert alone.outcome.wiring.dataset_versions == {}
