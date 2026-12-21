"""The replayed ``paste_check`` run (no network: the committed snapshot) as a report, with helpers
to look up one reference of the list. Every test reads lists in full
(:mod:`tests.support.full_reading`); the shipped DOI-only cap has its own tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from citeproof.model.manifest import Report
from citeproof.model.record import BibRecord, record_sort_key
from citeproof.model.verdict import VerificationResult
from citeproof.pipeline.orchestrator import RunOutcome
from citeproof.report.json_report import parse_json_report
from tests.golden.paste_check.scenario import run_replay
from tests.support.full_reading import full_reading


@pytest.fixture(autouse=True)
def _full_reading(request: pytest.FixtureRequest) -> Iterator[None]:
    """Each test reads lists in full (see :mod:`tests.support.full_reading`), except the tests of
    the shipped DOI-only cap itself."""
    if request.module.__name__.endswith("test_doi_only_styles"):
        yield
        return
    with full_reading():
        yield


@pytest.fixture(scope="package")
def outcome() -> RunOutcome:
    return run_replay()


@pytest.fixture(scope="package")
def report(outcome: RunOutcome) -> Report:
    return parse_json_report(outcome.outputs["report.json"])


def entry(report: Report, number: int) -> tuple[BibRecord, VerificationResult | None]:
    """The record and verification of the ``number``-th reference (1-based) of the list."""
    records = sorted(
        (r for r in report.result.records if r.read_tier is not None),
        key=lambda r: record_sort_key(r.record_id),
    )
    record = records[number - 1]
    v = next((v for v in report.result.verifications if v.record_id == record.record_id), None)
    return record, v
