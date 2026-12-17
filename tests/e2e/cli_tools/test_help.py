"""Help text of the extraction, correction and rendering commands."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.cli_tools.helpers import isolated_env, run_cli

COMMANDS = ("extract", "fix", "dedupe", "migrate-keys", "render")


@pytest.mark.parametrize("name", COMMANDS)
def test_help_has_examples(name: str, tmp_path: Path) -> None:
    done = run_cli([name, "--help"], cwd=tmp_path, env=isolated_env(tmp_path / "h"))
    assert done.code == 0, done.stderr
    assert "Examples" in done.stdout
    assert "citeproof " + name in done.stdout
    assert "Usage" in done.stdout


def test_root_help_lists_the_commands(tmp_path: Path) -> None:
    done = run_cli(["--help"], cwd=tmp_path, env=isolated_env(tmp_path / "h"))
    assert done.code == 0, done.stderr
    for name in COMMANDS:
        assert name in done.stdout
