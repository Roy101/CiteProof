"""The terminal summary counts and lists publications, not records.

The ``linked_paper`` fixture has each reference in ``refs.bib``, ``paper.bbl`` and
``paper.pdf``. A finding about one work (a retraction, a DOI that points elsewhere) is listed
once, under its ``.bib`` entry, and the reference count and verdict counts are per publication.
The run replays the committed snapshot of a live check.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.e2e.cli_core.helpers import Completed, isolated_env, run_cli

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

FIXTURE = Path(__file__).parent / "fixtures" / "linked_paper"
INPUTS = ("refs.bib", "paper.tex", "paper.pdf", "paper.bbl", "paper.aux")


@pytest.fixture(scope="module")
def summary(tmp_path_factory: pytest.TempPathFactory) -> Completed:
    base = tmp_path_factory.mktemp("linked")
    project = base / "paper"
    project.mkdir()
    for name in INPUTS:
        shutil.copy(FIXTURE / name, project / name)
    return run_cli(
        [
            "check",
            ".",
            "--replay",
            str(FIXTURE / "snapshot.cpsnap"),
            "--strict",
            "--as-of",
            "2026-12-14",
            "--format",
            "json",
            "--no-color",
        ],
        cwd=project,
        env=isolated_env(base / "home"),
    )


def test_counts_are_per_publication(summary: Completed) -> None:
    assert summary.code == 1, summary.stdout + summary.stderr  # errors at the default --fail-on error
    assert "check, 8 references (22 records across the input files), as of 2026-12-14, replayed" in (
        summary.stdout
    )
    refs_line = next(line for line in summary.stdout.splitlines() if line.startswith("  References"))
    counts = [int(part.split()[0]) for part in refs_line.split("References", 1)[1].split(",")]
    assert sum(counts) == 8


def test_each_finding_is_listed_once(summary: Completed) -> None:
    out = summary.stdout
    attention = out.split("Needs attention", 1)[1].split("\n\n", 1)[0]
    assert attention.count("Retracted:") == 1
    assert "wakefield1998ileal  Retracted" in attention
    assert "(refs.bib:" in attention.split("Retracted", 1)[1].splitlines()[0]
    assert attention.count("Identifier points elsewhere") == 1
    assert "smith2020missing" in attention
    assert "Never cited (1): goodfellow2016deep" in attention
    errors = out.split("Errors (", 1)[1].split("\n\n", 1)[0]
    assert errors.count("CP-STAT-001") == 1
    assert "paper.pdf" not in errors and "paper.bbl" not in errors
