"""scripts/ci.sh: tier dispatch (the tiers themselves run the real tools)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

CI = Path(__file__).resolve().parents[3] / "scripts" / "ci.sh"

BASH = shutil.which("bash") or "/bin/bash"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [BASH, str(CI), *args], capture_output=True, text=True, timeout=120, check=False, env=env
    )


def test_help_lists_tiers() -> None:
    res = _run("help")
    assert res.returncode == 0
    for tier in ("gate", "noengine", "live", "bench", "lint"):
        assert f"scripts/ci.sh {tier}" in res.stdout


def test_unknown_tier_fails() -> None:
    res = _run("nonsense")
    assert res.returncode == 2 and "unknown tier 'nonsense'" in res.stderr


def test_empty_opt_in_tier_is_not_a_failure() -> None:
    res = _run("bench", "-q", "tests/unit/support/test_ci_script.py")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "no tests selected" in res.stdout


def test_script_is_valid_bash() -> None:
    assert subprocess.run([BASH, "-n", str(CI)], check=False).returncode == 0


def test_windows_virtualenv_layout_is_found(tmp_path: Path) -> None:
    """A virtualenv made on Windows keeps its tools in Scripts/ rather than bin/."""
    scripts = tmp_path / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    for tool in ("python", "pytest"):
        stub = scripts / tool
        stub.write_bytes(f"#!/bin/sh\necho {tool} $*\n".encode())
        stub.chmod(0o755)
    res = _run("bench", "-q", env={**os.environ, "CITEPROOF_VENV": (tmp_path / "venv").as_posix()})
    assert res.returncode == 0, res.stdout + res.stderr
    assert "pytest -m benchmark -q" in res.stdout


def test_missing_virtualenv_is_reported(tmp_path: Path) -> None:
    res = _run("help", env={**os.environ, "CITEPROOF_VENV": (tmp_path / "none").as_posix()})
    assert res.returncode == 2 and "no virtualenv at" in res.stderr
