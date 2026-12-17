"""The HTML report is byte-identical across runs and processes (golden file).

Rewrite ``expected/sample_report.html`` with ``CITEPROOF_UPDATE_GOLDEN=1`` and review the diff.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tests.support.golden import assert_golden
from tests.support.processes import DEFAULT_SEEDS, assert_seed_independent, run_callable
from tests.unit.report_html.helpers import render_sample

EXPECTED = Path(__file__).resolve().parent / "expected" / "sample_report.html"


@pytest.mark.golden
def test_sample_report_matches_golden() -> None:
    assert_golden(render_sample(), EXPECTED)


def test_repeated_renders_are_identical() -> None:
    assert render_sample() == render_sample()


@pytest.mark.golden
def test_identical_across_processes_and_hash_seeds() -> None:
    runs = run_callable("tests.unit.report_html.helpers:render_sample", DEFAULT_SEEDS)
    digest = assert_seed_independent(runs)
    assert EXPECTED.is_file()
    assert digest == hashlib.sha256(EXPECTED.read_bytes()).hexdigest()


def test_statistics_intro_states_the_missing_data_policy() -> None:
    """docs/STATISTICS.md 1.4 and 2.3: only counts are omitted; ratios and distributions
    without an applicable subject are shown as not applicable, never hidden."""
    html = render_sample().decode("utf-8")
    assert "omitted with a diagnostic" not in html
    assert "ratios and distributions that do not apply are shown as not applicable" in html
