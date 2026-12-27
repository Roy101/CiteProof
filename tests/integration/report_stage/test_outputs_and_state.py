"""Report files and project state: written by a normal run, never by ``--dry-run``.

The dry-run checks compare a snapshot of the whole project directory (every file and its
hash) and a full SQL dump of the project store before and after the run.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.project_store import ProjectStore
from citeproof.adapters.storage.sqlite import (
    PROJECT_STORE_SCHEMA,
    USER_STORE_SCHEMA,
    open_database,
    project_store_path,
)
from citeproof.config.models import RunOptions
from citeproof.errors import StorageError, UsageError
from citeproof.model.enums import RunMode
from citeproof.pipeline import wiring
from citeproof.pipeline.orchestrator import Runtime, run_pipeline
from citeproof.pipeline.stages.report import write_outputs
from citeproof.report.json_report import parse_json_report
from citeproof.snapshot.replay import ReplayTransport
from tests.golden.extract_pdf_tex import scenario as source_scenario
from tests.golden.full_check import scenario as full_check
from tests.integration.report_stage.helpers import copy_project, db_dump, tree

pytestmark = pytest.mark.integration


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return copy_project(full_check.PROJECT, tmp_path / "project", full_check.PATHS)


@pytest.fixture
def store(project: Path) -> Iterator[ProjectStore]:
    conn = open_database(project_store_path(project), PROJECT_STORE_SCHEMA)
    try:
        yield ProjectStore(conn, clock=FakeClock(full_check.START))
    finally:
        conn.close()


def test_normal_run_writes_every_report_file_and_records_the_run(project: Path, store: ProjectStore) -> None:
    inputs_before = {name: (project / name).read_bytes() for name in full_check.PATHS}
    outcome = full_check.run_replay(root=project, dry_run=False, project_store=store)

    out_dir = project / "citeproof-out"
    written = {p.relative_to(out_dir).as_posix(): p.read_bytes() for p in out_dir.rglob("*") if p.is_file()}
    assert written == outcome.outputs
    golden = full_check.run_replay()
    assert written == golden.outputs, "a written run gives the same bytes as the dry run"
    for path in out_dir.rglob("*"):
        assert os.name == "nt" or path.stat().st_mode & 0o777 == 0o644
    # The inputs are never changed; corrections go to copies.
    assert {name: (project / name).read_bytes() for name in full_check.PATHS} == inputs_before

    runs = store.runs()
    assert len(runs) == 1
    run = runs[0]
    assert run.status == "finished"
    assert run.command == "check"
    assert run.result_hash == outcome.result_hash
    assert run.manifest == outcome.manifest
    stored = store.report(run.run_id)
    assert stored is not None
    assert parse_json_report(stored).manifest.result_hash == outcome.result_hash
    assert sorted(a.path for a in store.inputs()) == sorted(full_check.PATHS)


def test_dry_run_writes_no_project_files_and_no_project_state(project: Path, store: ProjectStore) -> None:
    files_before = tree(project)
    db_before = db_dump(store.conn)
    outcome = full_check.run_replay(root=project, dry_run=True, project_store=store)
    assert outcome.outputs, "the report bytes are still produced"
    assert tree(project) == files_before
    assert db_dump(store.conn) == db_before
    assert not (project / "citeproof-out").exists()


def test_dry_run_twice_then_normal_run(project: Path, store: ProjectStore) -> None:
    full_check.run_replay(root=project, dry_run=True, project_store=store)
    full_check.run_replay(root=project, dry_run=True, project_store=store)
    assert store.runs() == ()
    full_check.run_replay(root=project, dry_run=False, project_store=store)
    assert [r.status for r in store.runs()] == ["finished"]


def test_output_dir_option_is_honoured(project: Path, tmp_path: Path) -> None:
    target = tmp_path / "reports" / "nested"
    full_check.run_replay(root=project, dry_run=False, cfg=full_check.config(output_dir=str(target)))
    assert (target / "report.json").is_file()
    assert not (project / "citeproof-out").exists()
    relative = full_check.config(output_dir="build/citeproof")
    full_check.run_replay(root=project, dry_run=False, cfg=relative)
    assert (project / "build" / "citeproof" / "report.sarif").is_file()


def test_failed_write_marks_the_run_failed(project: Path, store: ProjectStore) -> None:
    (project / "citeproof-out").write_bytes(b"not a directory\n")
    with pytest.raises((StorageError, UsageError)):
        full_check.run_replay(root=project, dry_run=False, project_store=store)
    assert [r.status for r in store.runs()] == ["failed"]


def test_write_outputs_refuses_escaping_names(tmp_path: Path) -> None:
    with pytest.raises(UsageError):
        write_outputs({"../escape.json": b"{}\n"}, tmp_path / "out")
    assert not (tmp_path / "escape.json").exists()
    assert write_outputs({}, tmp_path / "unused") == ()
    assert not (tmp_path / "unused").exists()
    names = write_outputs({"b.txt": b"b", "sub/a.txt": b"a"}, tmp_path / "out")
    assert names == ("b.txt", "sub/a.txt")
    assert (tmp_path / "out" / "sub" / "a.txt").read_bytes() == b"a"


@pytest.mark.posix
@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_write_outputs_does_not_follow_a_symlinked_target(tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"keep\n")
    out = tmp_path / "out"
    out.mkdir()
    (out / "report.json").symlink_to(outside)
    with pytest.raises(UsageError):
        write_outputs({"report.json": b"{}\n"}, out)
    assert outside.read_bytes() == b"keep\n"


# --------------------------------------------------------------------------- user store
def _online(root: Path, conn: sqlite3.Connection, *, dry_run: bool, no_store: bool) -> None:
    """An online ``check`` whose registry answers come from the recorded snapshot, its requests
    sent as the version that made the recording did (DBLP's request names the version)."""
    source = source_scenario.load_bundle()
    clock = FakeClock(full_check.START)
    options = RunOptions(
        command="check", mode=RunMode.ONLINE, as_of=full_check.AS_OF, dry_run=dry_run, no_store=no_store
    )
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(root),
        user_conn=conn,
        network=ReplayTransport(source, strict=True),
    )
    with mock.patch.object(wiring, "__version__", source.manifest.tool_version):
        run_pipeline(full_check.PATHS, config=full_check.config(), options=options, runtime=runtime)


def test_no_store_skips_user_store_writes(project: Path, tmp_path: Path) -> None:
    conn = open_database(tmp_path / "user.sqlite", USER_STORE_SCHEMA)
    try:
        before = db_dump(conn)
        files_before = tree(project)
        _online(project, conn, dry_run=True, no_store=True)
        assert db_dump(conn) == before
        assert tree(project) == files_before
    finally:
        conn.close()


def test_dry_run_still_fills_the_user_store(project: Path, tmp_path: Path) -> None:
    # Dry run keeps the run replayable: cache, evidence and snapshot are written to the user
    # store, while the project directory stays untouched.
    conn = open_database(tmp_path / "user.sqlite", USER_STORE_SCHEMA)
    try:
        before = db_dump(conn)
        files_before = tree(project)
        _online(project, conn, dry_run=True, no_store=False)
        assert db_dump(conn) != before
        assert tree(project) == files_before
    finally:
        conn.close()
