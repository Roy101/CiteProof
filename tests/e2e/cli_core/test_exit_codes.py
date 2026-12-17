"""Every exit code of ARCHITECTURE.md section 16 is reachable, and every error message says what
happened and what to do next.

Codes 2-6 run the real command in a subprocess; code 70 (an internal error) needs a fault, so
it is injected into the in-process application.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from citeproof.cli import common
from citeproof.cli.app import build_app
from citeproof.errors import DeterminismViolation
from tests.e2e.cli_core.helpers import isolated_env, run_cli, write_project
from tests.golden.full_check import scenario as full_check

pytestmark = pytest.mark.e2e

SNAPSHOT = str(full_check.SNAPSHOT)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return isolated_env(tmp_path / "home")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return write_project(tmp_path / "paper")


def _assert_error(done: object, code: int, *fragments: str) -> None:
    out = getattr(done, "stdout", "") + getattr(done, "stderr", "")
    assert getattr(done, "code", None) == code, out
    stderr = getattr(done, "stderr", "")
    assert stderr.startswith("error: "), stderr
    # a second line tells the user what to do next
    assert len(stderr.strip().splitlines()) >= 2, stderr
    for fragment in fragments:
        assert fragment in out, out


@pytest.mark.parametrize(
    ("args", "fragment"),
    [
        (["check", "refs.bib", "--set", "nosuch.key=1"], "nosuch: unknown key"),
        (["check", "refs.bib", "--format", "pdfx"], "unknown report format"),
        (["check", "refs.bib", "--as-of", "13/12/2026"], "--as-of 13/12/2026 is not a calendar date"),
        (["check", "refs.bib", "--as-of", "2026-02-30"], "--as-of 2026-02-30 is not a calendar date"),
        (["check", "refs.bib", "--as-of", "2026-13-01"], "--as-of 2026-13-01 is not a calendar date"),
        (["check", "refs.bib", "--offline", "--replay", "x.cpsnap"], "cannot be combined"),
        (["check", "refs.bib", "--strict"], "--strict applies to replays only"),
        (["check", "refs.bib", "--fail-on", "fatal"], "--fail-on fatal"),
        (
            ["check", "refs.bib", "--dry-run", "--write-baseline", "b.json"],
            "cannot be combined with --dry-run",
        ),
        (["verify", "refs.bib", "--providers", "nosuch"], "not an enabled registry"),
        (["check"], "no input given"),
    ],
)
def test_exit_2_usage_and_configuration(
    project: Path, env: dict[str, str], args: list[str], fragment: str
) -> None:
    _assert_error(
        run_cli([*args, "--offline"] if "--replay" not in args else args, cwd=project, env=env), 2, fragment
    )


def test_exit_2_as_of_conflicting_with_the_snapshot(project: Path, env: dict[str, str]) -> None:
    done = run_cli(
        ["replay", SNAPSHOT, "refs.bib", "--as-of", "2025-01-01", "--dry-run"], cwd=project, env=env
    )
    _assert_error(done, 2, "conflicts with the snapshot's as_of_date 2026-12-11")


def test_exit_2_unknown_option_is_a_click_usage_error(project: Path, env: dict[str, str]) -> None:
    done = run_cli(["check", "refs.bib", "--bogus"], cwd=project, env=env)
    assert done.code == 2
    assert "No such option" in done.stderr


@pytest.mark.parametrize(
    ("args", "fragment"),
    [
        (["check", "missing.bib"], "does not exist"),
        (["check", "refs.bib", "--project-root", "sub"], "project folder sub does not exist"),
        (["check", "refs.bib", "--baseline", "none.json"], "create it with --write-baseline"),
    ],
)
def test_exit_3_input(project: Path, env: dict[str, str], args: list[str], fragment: str) -> None:
    _assert_error(run_cli([*args, "--offline", "--no-store"], cwd=project, env=env), 3, fragment)


def test_exit_3_input_outside_the_project_root(tmp_path: Path, env: dict[str, str]) -> None:
    project = write_project(tmp_path / "paper")
    other = write_project(tmp_path / "other", tex=None)
    done = run_cli(
        ["check", str(other / "refs.bib"), "--project-root", ".", "--offline", "--no-store"],
        cwd=project,
        env=env,
    )
    _assert_error(done, 3, "lies outside the project folder")


def test_exit_4_required_engine_unavailable(project: Path, env: dict[str, str]) -> None:
    args = [
        "check",
        "refs.bib",
        "--offline",
        "--no-store",
        "--dry-run",
        "--style",
        "plain",
        "--set",
        "style.require_engine=true",
    ]
    # Without an OS sandbox official styles still render (limits only), so hide TeX itself.
    no_tex = {**env, "PATH": str(Path(sys.executable).parent)}
    _assert_error(run_cli(args, cwd=project, env=no_tex), 4, "cannot be rendered", "Install TeX Live")


def test_exit_5_corrupt_snapshot(project: Path, env: dict[str, str]) -> None:
    (project / "bad.cpsnap").write_bytes(b"not a zip archive")
    _assert_error(
        run_cli(["replay", "bad.cpsnap", "refs.bib"], cwd=project, env=env), 5, "not a valid snapshot"
    )


def test_exit_5_strict_replay_miss(project: Path, env: dict[str, str]) -> None:
    done = run_cli(["replay", SNAPSHOT, "refs.bib", "--strict", "--dry-run"], cwd=project, env=env)
    _assert_error(done, 5, "no recorded outcome")


def test_exit_5_unknown_snapshot(project: Path, env: dict[str, str]) -> None:
    _assert_error(
        run_cli(["replay", "missing.cpsnap", "refs.bib"], cwd=project, env=env), 5, "does not exist"
    )


def test_exit_6_storage(project: Path, env: dict[str, str]) -> None:
    (project / ".citeproof").write_text("a file where the project state folder belongs", encoding="utf-8")
    done = run_cli(["check", "refs.bib", "--offline", "--no-store"], cwd=project, env=env)
    _assert_error(done, 6, "cannot create database directory", "--dry-run skips the project state")


# ----------------------------------------------------------------------------- exit 70
@pytest.mark.parametrize(
    ("fault", "fragment"),
    [
        (RuntimeError("boom"), "internal error: RuntimeError: boom"),
        (DeterminismViolation("self-check: replay gave another result_hash"), "self-check"),
    ],
)
def test_exit_70_internal_error(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: Exception, fragment: str
) -> None:
    def explode(*_args: object, **_kwargs: object) -> object:
        raise fault

    monkeypatch.setattr(common, "execute_run", explode)
    monkeypatch.chdir(project)
    env = isolated_env(tmp_path / "home")
    result = CliRunner().invoke(build_app(), ["check", "refs.bib", "--offline", "--no-store"], env=env)
    assert result.exit_code == 70, result.output
    assert fragment in result.stderr
    assert "bug in CiteProof" in result.stderr
    assert "Traceback" not in result.stderr  # only with --verbose


def test_exit_70_verbose_prints_the_traceback(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("boom")

    monkeypatch.setattr(common, "execute_run", explode)
    monkeypatch.chdir(project)
    result = CliRunner().invoke(
        build_app(), ["check", "refs.bib", "--offline", "-v"], env=isolated_env(tmp_path / "home")
    )
    assert result.exit_code == 70
    assert "Traceback" in result.stderr


def test_exit_0_and_1(project: Path, env: dict[str, str]) -> None:
    failing = run_cli(
        ["check", "refs.bib", "main.tex", "--offline", "--no-store", "--dry-run"], cwd=project, env=env
    )
    assert failing.code == 1, failing.stderr
    assert failing.stderr == ""
    passing = run_cli(
        ["check", "refs.bib", "main.tex", "--offline", "--no-store", "--dry-run", "--fail-on", "off"],
        cwd=project,
        env=env,
    )
    assert passing.code == 0, passing.stderr
    assert "Passed (the severity gate is off)" in passing.stdout
