"""The commands of the CI guide (docs/site/pages/ci.md) work as written.

The guide's baseline command, run from the repository root, must write the baseline file that
the guide's check command reads; the check command must then run (offline here) and write the
SARIF report instead of stopping with exit code 3. The commands are taken from the page itself,
so the test fails when the page and the program disagree.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from tests.e2e.cli_core.helpers import BIB, TEX, isolated_env, run_cli

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

ROOT = Path(__file__).resolve().parents[3]
PAGE = ROOT / "docs" / "site" / "pages" / "ci.md"


def _command(prefix: str) -> list[str]:
    """The first command of the page that starts with ``prefix`` (continuation lines joined,
    comments removed)."""
    text = PAGE.read_text(encoding="utf-8").replace("\\\n", " ")
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(prefix):
            return shlex.split(line.split("  #", 1)[0])
    raise AssertionError(f"the CI guide has no command starting with {prefix!r}")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "paper").mkdir(parents=True)
    (repo / "paper" / "refs.bib").write_text(BIB, encoding="utf-8", newline="\n")
    (repo / "paper" / "main.tex").write_text(TEX, encoding="utf-8", newline="\n")
    return repo


def test_the_guide_writes_the_baseline_where_its_check_reads_it(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    env = isolated_env(tmp_path / "home")
    create = _command("citeproof baseline create")
    assert "--project-root" in create
    done = run_cli([*create[1:], "--offline"], cwd=repo, env=env)
    assert done.code == 0, done.stdout + done.stderr
    assert (repo / ".citeproof" / "baseline.json").is_file()
    assert not (repo / "paper" / ".citeproof").exists()

    check = _command("citeproof check paper/refs.bib")
    assert "--baseline" not in check  # the first run of the guide has no baseline yet
    without_unchecked = [a for a in check[1:] if a != "--fail-on-unchecked"]
    first = run_cli([*without_unchecked, "--offline"], cwd=repo, env=env)
    assert first.code in (0, 1), first.stdout + first.stderr
    assert (repo / "citeproof-out" / "report.sarif").is_file()

    workflow = PAGE.read_text(encoding="utf-8")
    baseline = re.search(r"baseline=\(--baseline (\S+)\)", workflow)
    assert baseline is not None
    with_baseline = run_cli(
        [*without_unchecked, "--baseline", baseline.group(1), "--offline"], cwd=repo, env=env
    )
    # the findings accepted in the baseline no longer fail the run
    assert with_baseline.code == 0, with_baseline.stdout + with_baseline.stderr
