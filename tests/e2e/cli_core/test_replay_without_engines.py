"""A snapshot recorded without TeX replays to the same result on a computer with TeX.

An engine that is missing during a live run (no TeX installation: the browser edition, a pip
install on Windows without MiKTeX) is an input of the result. The run records the missing
style lookup and the unavailable bibtex in its snapshot, and a replay reuses those recorded
outcomes instead of reporting "no recorded bibtex rendering", also under ``--strict``.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from tests.e2e.cli_core.helpers import Completed, isolated_env, run_cli, write_project

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

AS_OF = "2026-12-11"


def _no_tex_env(home: Path) -> dict[str, str]:
    """An environment whose ``PATH`` holds only the interpreter's folder (no TeX programs)."""
    env = isolated_env(home)
    env["PATH"] = os.path.dirname(sys.executable)
    return env


def _report(out: Path) -> dict[str, object]:
    loaded: dict[str, object] = json.loads((out / "report.json").read_bytes())
    return loaded


def _record_without_tex(tmp_path: Path) -> tuple[Path, dict[str, str], str, Path]:
    if shutil.which("kpsewhich", path=os.path.dirname(sys.executable)) is not None:
        pytest.skip("the interpreter's folder holds a TeX installation")
    project = write_project(tmp_path / "project")
    env = _no_tex_env(tmp_path / "home")
    live = run_cli(
        ["check", ".", "--offline", "--as-of", AS_OF, "--format", "json", "--out", str(tmp_path / "live")],
        cwd=project,
        env=env,
    )
    assert live.code in (0, 1), live.stdout + live.stderr
    report = _report(tmp_path / "live")
    manifest = report["manifest"]
    assert isinstance(manifest, dict)
    renders = report["result"]["renders"]  # type: ignore[index]
    assert [r["status"] for r in renders] == ["unavailable"]
    exported = run_cli(
        ["snapshot", "export", str(manifest["snapshot_id"]), "--output", str(tmp_path / "s.cpsnap")],
        cwd=project,
        env=env,
    )
    assert exported.code == 0, exported.stdout + exported.stderr
    return project, env, str(manifest["result_hash"]), tmp_path / "s.cpsnap"


def _strict_replay(project: Path, env: dict[str, str], snapshot: Path, out: Path) -> Completed:
    return run_cli(
        [
            "check",
            ".",
            "--replay",
            str(snapshot),
            "--strict",
            "--as-of",
            AS_OF,
            "--format",
            "json",
            "--out",
            str(out),
        ],
        cwd=project,
        env=env,
    )


def test_a_no_tex_snapshot_replays_strictly_without_tex(tmp_path: Path) -> None:
    project, env, live_hash, snapshot = _record_without_tex(tmp_path)
    done = _strict_replay(project, env, snapshot, tmp_path / "replay")
    assert done.code in (0, 1), done.stdout + done.stderr
    assert _report(tmp_path / "replay")["manifest"]["result_hash"] == live_hash  # type: ignore[index]


@pytest.mark.tex
def test_a_no_tex_snapshot_replays_strictly_with_tex(tmp_path: Path) -> None:
    if shutil.which("kpsewhich") is None or shutil.which("bibtex") is None:
        pytest.skip("TeX Live is not installed")
    project, _env, live_hash, snapshot = _record_without_tex(tmp_path)
    with_tex = isolated_env(tmp_path / "home")  # the full PATH, TeX included
    done = _strict_replay(project, with_tex, snapshot, tmp_path / "replay")
    assert done.code in (0, 1), done.stdout + done.stderr
    replayed = _report(tmp_path / "replay")
    assert replayed["manifest"]["result_hash"] == live_hash  # type: ignore[index]
    renders = replayed["result"]["renders"]  # type: ignore[index]
    assert [r["reason"] for r in renders] == ["kpsewhich is not installed (no TeX installation found)"]
