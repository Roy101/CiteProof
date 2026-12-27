"""``citeproof replay`` and ``citeproof check --replay`` reproduce the golden reports.

The committed ``full_check`` snapshot is replayed in a subprocess over a copy of its project
(``paper.pdf``, ``paper.tex``, ``refs.bib``) with every report format. The files written by the
command line are byte-identical to the golden files and to the in-process pipeline run, and
the replay is recorded in the project state as a ``check`` in replay mode.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from citeproof.adapters.storage.sqlite import project_store_path
from tests.e2e.cli_core.helpers import Completed, isolated_env, run_cli
from tests.golden.full_check import scenario as full_check
from tests.integration.report_stage.helpers import copy_project, tree

pytestmark = [pytest.mark.e2e, pytest.mark.golden, pytest.mark.slow]

SNAPSHOT = str(full_check.SNAPSHOT)


@pytest.fixture(scope="module")
def in_process() -> dict[str, bytes]:
    return full_check.run_replay().outputs


def _written(out: Path) -> dict[str, bytes]:
    return {p.relative_to(out).as_posix(): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()}


def _replay(tmp_path: Path, *args: str) -> tuple[Path, Completed]:
    project = copy_project(full_check.PROJECT, tmp_path / "project", full_check.PATHS)
    env = isolated_env(tmp_path / "home")
    done = run_cli([*args, *full_check.PATHS, "--format", "all", "--strict"], cwd=project, env=env)
    return project, done


@pytest.fixture(scope="module")
def replayed(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Completed]:
    return _replay(tmp_path_factory.mktemp("replay"), "replay", SNAPSHOT)


def test_replay_writes_the_in_process_bytes(
    replayed: tuple[Path, Completed], in_process: dict[str, bytes]
) -> None:
    project, done = replayed
    assert done.code == 0, done.stdout + done.stderr
    assert _written(project / "citeproof-out") == in_process


def _recorded_interpreter() -> tuple[str, str]:
    versions = json.loads((full_check.EXPECTED_DIR / "report.json").read_bytes())["manifest"]["versions"]
    return versions["python"], versions["unicodedata"]


def test_replay_matches_the_golden_files(replayed: tuple[Path, Completed]) -> None:
    project, done = replayed
    assert done.code == 0, done.stderr
    written = _written(project / "citeproof-out")
    report = json.loads(written["report.json"])
    versions = report["manifest"]["versions"]
    if (versions["python"], versions["unicodedata"]) != _recorded_interpreter():
        pytest.skip("the golden files were written with another Python version")
    expected = _written(full_check.EXPECTED_DIR)
    assert sorted(written) == sorted(expected)
    different = sorted(name for name in expected if written[name] != expected[name])
    assert different == []


def test_replay_summary_and_project_state(replayed: tuple[Path, Completed]) -> None:
    project, done = replayed
    assert "check, 5 references (9 records across the input files), as of 2026-12-11, replayed" in done.stdout
    # verdicts are counted per publication: four PDF references align with four of the five entries
    # vaswani2017attention: OpenAlex merges the arXiv preprint and the NeurIPS paper, and DBLP's
    # proceedings record confirms the cited version (resolve.merged_work_version@1)
    assert "References  5 verified\n" in done.stdout
    assert "Never cited (1): hochreiter1997long" in done.stdout
    assert "Passed: no new finding at or above 'error'." in done.stdout
    conn = sqlite3.connect(project_store_path(project))
    try:
        rows = conn.execute("SELECT command, mode, status, as_of_date FROM runs").fetchall()
    finally:
        conn.close()
    assert rows == [("check", "replay", "finished", "2026-12-11")]


def test_check_with_replay_option_gives_the_same_files(
    tmp_path: Path, replayed: tuple[Path, Completed]
) -> None:
    project, done = _replay(tmp_path, "check", "--replay", SNAPSHOT)
    assert done.code == 0, done.stderr
    assert _written(project / "citeproof-out") == _written(replayed[0] / "citeproof-out")


def test_global_options_before_the_command(tmp_path: Path, replayed: tuple[Path, Completed]) -> None:
    project, done = _replay(tmp_path, "--replay", SNAPSHOT, "--no-color", "check")
    assert done.code == 0, done.stderr
    assert _written(project / "citeproof-out") == _written(replayed[0] / "citeproof-out")


def test_dry_run_replay_changes_nothing(tmp_path: Path) -> None:
    project = copy_project(full_check.PROJECT, tmp_path / "project", full_check.PATHS)
    before = tree(project)
    env = isolated_env(tmp_path / "home")
    done = run_cli(["replay", SNAPSHOT, *full_check.PATHS, "--dry-run", "--strict"], cwd=project, env=env)
    assert done.code == 0, done.stderr
    assert "none written (--dry-run)" in done.stdout
    assert tree(project) == before
