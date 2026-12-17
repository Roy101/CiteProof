"""Golden SARIF logs: exact bytes for the hand-built reports, and validity plus determinism for
the SARIF of the replayed golden scenarios (their results are owned by other golden tests).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from citeproof.model.manifest import Report
from citeproof.report.sarif import to_sarif
from citeproof.report.sarif_validate import SarifSchema, validate
from tests.support.golden import assert_golden
from tests.unit.report_sarif.builders import bib_report, empty_report, pdf_only_report, pdf_report

GOLDEN = Path(__file__).resolve().parent / "golden"

CASES: dict[str, Callable[[], Report]] = {
    "bib.sarif": bib_report,
    "bib_baseline.sarif": lambda: bib_report(baseline=True),
    "pdf_tex.sarif": pdf_report,
    "pdf_only.sarif": pdf_only_report,
    "empty.sarif": empty_report,
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_golden_bytes(name: str) -> None:
    assert_golden(to_sarif(CASES[name]()), GOLDEN / name)


@pytest.mark.parametrize("name", sorted(CASES))
def test_every_committed_golden_validates(name: str, sarif_schema: SarifSchema) -> None:
    data = (GOLDEN / name).read_bytes()
    assert validate(data, sarif_schema) == ()


def test_no_unlisted_golden_files() -> None:
    assert sorted(p.name for p in GOLDEN.glob("*.sarif")) == sorted(CASES)


def _verify_bib() -> Report:
    from tests.golden.verify_bib.scenario import run_replay

    return run_replay().report


def _extract_pdf_tex() -> Report:
    from tests.golden.extract_pdf_tex.scenario import run_replay

    return run_replay().report


SCENARIOS: dict[str, Callable[[], Report]] = {"verify_bib": _verify_bib, "extract_pdf_tex": _extract_pdf_tex}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_replayed_scenario_sarif_is_valid_and_deterministic(name: str, sarif_schema: SarifSchema) -> None:
    first = SCENARIOS[name]()
    data = to_sarif(first)
    assert validate(data, sarif_schema) == ()
    assert to_sarif(SCENARIOS[name]()) == data  # a second replay gives the same bytes
    assert len(json.loads(data)["runs"][0]["results"]) == len(first.result.issues)
