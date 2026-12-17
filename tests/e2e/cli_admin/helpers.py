"""Shared helpers of the administration command tests: an in-process runner with an isolated
user store, and a checked project."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from typer.testing import CliRunner, Result

from citeproof.cli.app import build_app
from tests.e2e.cli_core.helpers import isolated_env, write_project

__all__ = ["ANSI", "AS_OF", "checked_project", "invoke", "isolated_env", "write_project"]

#: Fixed reference date of every test run (results do not depend on the day the tests run).
AS_OF = "2026-12-11"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def invoke(args: Sequence[str], env: dict[str, str]) -> Result:
    """Run ``citeproof ARGS`` in-process (stdout and stderr are kept apart)."""
    return CliRunner().invoke(build_app(), list(args), env=env)


def checked_project(root: Path, env: dict[str, str], *, extra: Sequence[str] = ()) -> Path:
    """A small project that has been checked offline once (project state, snapshot, reports)."""
    write_project(root)
    result = invoke(
        [
            "check",
            str(root / "refs.bib"),
            str(root / "main.tex"),
            "--offline",
            "--fail-on",
            "off",
            "--as-of",
            AS_OF,
            *extra,
        ],
        env,
    )
    assert result.exit_code == 0, result.output
    return root
