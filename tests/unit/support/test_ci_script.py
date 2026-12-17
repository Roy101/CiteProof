"""scripts/ci.sh: tier dispatch (the tiers themselves run the real tools)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

CI = Path(__file__).resolve().parents[3] / "scripts" / "ci.sh"

BASH = shutil.which("bash") or "/bin/bash"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([BASH, str(CI), *args], capture_output=True, text=True, timeout=120, check=False)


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
