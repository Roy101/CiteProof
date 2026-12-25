"""Golden ``paste_check``: the full ``check`` pipeline over a pasted reference list, replayed
with ``as_of`` 2026-12-12 and a fixed clock, gives byte-identical report files, among them the
corrected list, the annotated list, ``reference-list.json``/``.csv`` and ``references.bib``."""

from __future__ import annotations

import json

import pytest

from citeproof.model.enums import Verdict
from citeproof.pipeline.orchestrator import RunOutcome
from citeproof.report.json_report import parse_json_report
from tests.golden.paste_check.scenario import EXPECTED_DIR, PROJECT, load_bundle, run_replay
from tests.support.golden import assert_golden, update_mode

pytestmark = [pytest.mark.golden, pytest.mark.integration]

EXPECTED_FILES = sorted(
    [
        "evidence.json",
        "report.json",
        "duplicates.csv",
        "issues.csv",
        "metrics.csv",
        "metrics_breakdown.csv",
        "references.csv",
        "related.csv",
        "report.sarif",
        "report.html",
        "references.corrected.txt",
        "references.annotated.txt",
        "reference-list.json",
        "reference-list.csv",
        "references.bib",
    ]
)


@pytest.fixture(scope="module")
def outcome() -> RunOutcome:
    return run_replay()


def test_every_format_produces_its_files(outcome: RunOutcome) -> None:
    assert sorted(outcome.outputs) == EXPECTED_FILES


def _recorded_interpreter() -> tuple[str, str] | None:
    path = EXPECTED_DIR / "report.json"
    if not path.is_file():
        return None
    versions = json.loads(path.read_bytes())["manifest"]["versions"]
    return versions["python"], versions["unicodedata"]


@pytest.mark.parametrize("name", EXPECTED_FILES)
def test_output_is_byte_identical_to_golden(outcome: RunOutcome, name: str) -> None:
    recorded = _recorded_interpreter()
    versions = outcome.manifest.versions
    if not update_mode() and recorded is not None and recorded != (versions.python, versions.unicodedata):
        pytest.skip(f"golden files were written with Python {recorded[0]}, this is {versions.python}")
    assert_golden(outcome.outputs[name], EXPECTED_DIR / name)


def test_no_stray_golden_files() -> None:
    if update_mode():
        pytest.skip("the expected directory is being rewritten")
    present = sorted(p.name for p in EXPECTED_DIR.iterdir() if p.is_file())
    assert present == EXPECTED_FILES


def test_replay_is_the_recorded_run(outcome: RunOutcome) -> None:
    assert outcome.manifest.snapshot_id == load_bundle().manifest.snapshot_id
    parsed = parse_json_report(outcome.outputs["report.json"])
    assert parsed.manifest.result_hash == outcome.result_hash


def test_the_list_holds_one_reference_of_each_kind(outcome: RunOutcome) -> None:
    verdicts = [
        v.verdict for v in sorted(outcome.result.verifications, key=lambda v: int(v.record_id.split(":")[1]))
    ]
    assert verdicts == [
        Verdict.VERIFIED,
        Verdict.ID_POINTS_ELSEWHERE,
        Verdict.VERIFIED_WITH_CORRECTIONS,
        Verdict.VERIFIED_WITH_CORRECTIONS,
        Verdict.VERIFIED_WITH_CORRECTIONS,
        Verdict.LIKELY_FABRICATED,
        Verdict.NOT_CHECKED,
    ]


def test_corrected_list_keeps_order_and_untouched_text(outcome: RunOutcome) -> None:
    given = (PROJECT / "refs.txt").read_text(encoding="utf-8").splitlines()[1:]
    corrected = outcome.outputs["references.corrected.txt"].decode("utf-8").splitlines()
    assert len(corrected) == len(given)
    for before, after in zip(given, corrected, strict=True):
        assert before.split(" ", 1)[0] == after.split(" ", 1)[0]
    # unchanged, likely not real and unreadable references are the user's text exactly
    # a year that the record of the reference's own DOI does not agree on is only reported
    for i in (0, 1, 2, 5, 6):
        assert corrected[i] == given[i]
    assert "512\u2013530" in corrected[3]
    # a printed DOI of another work is reported with the matching work's DOI, never replaced
    assert corrected[1] == given[1] and "10.9999/mel.2020.0201" not in corrected[1]
    # a DOI found for a reference that prints none is reported, never added
    assert corrected[4] == given[4] and "10.9999/jhe" not in corrected[4]
