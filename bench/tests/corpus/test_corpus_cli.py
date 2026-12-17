"""The ``citeproof-bench`` console script: command registration and the corpus commands."""

from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest
from citeproof_bench.cli import build_app, registered_modules
from typer.testing import CliRunner

BENCH = pathlib.Path(sys.executable).with_name("citeproof-bench")


def test_corpus_commands_are_registered() -> None:
    assert "citeproof_bench.generators.commands" in registered_modules()
    result = CliRunner().invoke(build_app(), ["--help"])
    assert result.exit_code == 0
    for name in ("build", "verify", "source"):
        assert name in result.output


def test_build_and_verify_through_the_cli(tmp_path: pathlib.Path) -> None:
    app = build_app()
    out = tmp_path / "corpus"
    result = CliRunner().invoke(app, ["build", "--out", str(out), "--no-compile", "--suite", "G,F"])
    assert result.exit_code == 0, result.output
    assert "tree hash:" in result.output
    result = CliRunner().invoke(app, ["verify", "--corpus", str(out)])
    assert result.exit_code == 0, result.output
    assert "corpus verified" in result.output
    (out / "gold" / "cases.jsonl").write_text("{}\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["verify", "--corpus", str(out), "--no-rebuild"])
    assert result.exit_code == 3


def test_source_rejects_unknown_pool(tmp_path: pathlib.Path) -> None:
    result = CliRunner().invoke(build_app(), ["source", "nowhere", "--raw", str(tmp_path)])
    assert result.exit_code != 0


@pytest.mark.skipif(not BENCH.is_file(), reason="the console script is not installed")
def test_console_script_runs_in_a_fresh_process() -> None:
    done = subprocess.run([str(BENCH), "--help"], capture_output=True, text=True, timeout=120, check=False)  # noqa: S603 - fixed argv, no shell
    assert done.returncode == 0 and "verify" in done.stdout
