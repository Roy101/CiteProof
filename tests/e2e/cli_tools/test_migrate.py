"""``citeproof migrate-keys``: the diff by default (no file changes), in-place rewriting with
``--write``, and the key-map formats (dedupe's migration map, CSV, a JSON object)."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from tests.e2e.cli_tools.helpers import GOLDEN, ROOT, copy_project, isolated_env, outputs, run_cli, tree

pytestmark = [pytest.mark.e2e]

FIXTURES = ROOT / "tests" / "fixtures" / "keymigrate"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return copy_project(FIXTURES, tmp_path / "project", ["sample.tex", "map.json"])


def test_dry_run_by_default_prints_the_golden_diff_and_changes_no_file(project: Path, tmp_path: Path) -> None:
    before = tree(project)
    done = run_cli(
        ["migrate-keys", "--map", "map.json", "sample.tex"], cwd=project, env=isolated_env(tmp_path / "h")
    )
    assert done.code == 0, done.stderr
    assert tree(project) == before
    assert done.stdout.encode("utf-8") == (FIXTURES / "sample.expected.diff").read_bytes()
    assert "citation key reference(s) renamed in 1 of 1 file(s)" in done.stderr
    assert "add --write" in done.stderr


def test_write_rewrites_in_place_and_keeps_permissions(project: Path, tmp_path: Path) -> None:
    target = project / "sample.tex"
    if sys.platform != "win32":
        os.chmod(target, 0o640)
    done = run_cli(
        ["migrate-keys", "--map", "map.json", "sample.tex", "--write"],
        cwd=project,
        env=isolated_env(tmp_path / "h"),
    )
    assert done.code == 0, done.stderr
    assert done.stdout == ""
    assert target.read_bytes() == (FIXTURES / "sample.expected.tex").read_bytes()
    if sys.platform != "win32":
        assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert "Rewrote 1 file(s): sample.tex" in done.stderr
    again = run_cli(
        ["migrate-keys", "--map", "map.json", "sample.tex", "--write"],
        cwd=project,
        env=isolated_env(tmp_path / "h"),
    )
    assert again.code == 0
    assert target.read_bytes() == (FIXTURES / "sample.expected.tex").read_bytes()
    assert "No citation" in again.stderr


def test_dry_run_option_wins_over_write(project: Path, tmp_path: Path) -> None:
    before = tree(project)
    done = run_cli(
        ["migrate-keys", "--map", "map.json", "sample.tex", "--write", "--dry-run"],
        cwd=project,
        env=isolated_env(tmp_path / "h"),
    )
    assert done.code == 0, done.stderr
    assert tree(project) == before
    assert done.stdout.startswith("--- a/sample.tex")


def test_csv_map_and_folder_input(project: Path, tmp_path: Path) -> None:
    pairs = json.loads((FIXTURES / "map.json").read_text(encoding="utf-8"))
    rows = ["# renames for the sample", "old,new", *(f"{a},{b}" for a, b in pairs.items())]
    (project / "map.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    sub = project / "chapters"
    sub.mkdir()
    (sub / "intro.tex").write_bytes((FIXTURES / "sample.tex").read_bytes())
    done = run_cli(
        ["migrate-keys", "--map", "map.csv", "chapters", "--write"],
        cwd=project,
        env=isolated_env(tmp_path / "h"),
    )
    assert done.code == 0, done.stderr
    assert (sub / "intro.tex").read_bytes() == (FIXTURES / "sample.expected.tex").read_bytes()
    assert (project / "sample.tex").read_bytes() == (FIXTURES / "sample.tex").read_bytes()


def test_migration_map_written_by_dedupe(tmp_path: Path) -> None:
    project = copy_project(GOLDEN / "dedupe" / "project", tmp_path / "project", ["paper.tex", "refs.bib"])
    env = isolated_env(tmp_path / "h")
    first = run_cli(["dedupe", "refs.bib", "paper.tex"], cwd=project, env=env)
    assert first.code == 0, first.stderr
    assert "migration-map.json" in outputs(project / "citeproof-out")
    for map_name in ("migration-map.json", "migration-map.csv"):
        done = run_cli(
            ["migrate-keys", "--map", f"citeproof-out/{map_name}", "paper.tex"], cwd=project, env=env
        )
        assert done.code == 0, done.stderr
        assert "-ResNets \\cite{he2016deep}" in done.stdout
        assert "+ResNets \\cite{HeZRS16}" in done.stdout
    assert (project / "paper.tex").read_bytes() == (GOLDEN / "dedupe" / "project" / "paper.tex").read_bytes()


def test_map_errors(project: Path, tmp_path: Path) -> None:
    env = isolated_env(tmp_path / "h")
    (project / "chain.json").write_text('{"a": "b", "b": "c"}', encoding="utf-8")
    done = run_cli(["migrate-keys", "--map", "chain.json", "sample.tex"], cwd=project, env=env)
    assert done.code == 2
    assert "not flattened" in done.stderr
    (project / "broken.json").write_text('{"a": ', encoding="utf-8")
    done = run_cli(["migrate-keys", "--map", "broken.json", "sample.tex"], cwd=project, env=env)
    assert done.code == 3
    assert "not valid JSON" in done.stderr
    done = run_cli(["migrate-keys", "--map", "missing.json", "sample.tex"], cwd=project, env=env)
    assert done.code == 3
    assert "does not exist" in done.stderr
    done = run_cli(["migrate-keys", "sample.tex"], cwd=project, env=env)
    assert done.code == 2
    assert "--map MAP is required" in done.stderr
    done = run_cli(["migrate-keys", "--map", "map.json", "nothing.tex"], cwd=project, env=env)
    assert done.code == 3
    assert "does not exist" in done.stderr
