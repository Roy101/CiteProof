"""Golden ``full_check``: the full ``check`` pipeline over the PDF + ``.tex`` + ``.bib`` project,
replayed with ``as_of`` 2026-12-11 and a fixed clock, gives byte-identical files for every
report format."""

from __future__ import annotations

import hashlib
import json

import pytest

from citeproof.model.base import canonical_dumps, stable_jsonable
from citeproof.pipeline.orchestrator import COMMAND_STAGES, RunOutcome
from citeproof.pipeline.stages.report import DIFF_FILE, FORMAT_FILES
from citeproof.report.csv_report import read_csv
from citeproof.report.json_report import parse_json_report
from tests.golden.full_check.scenario import AS_OF, EXPECTED_DIR, PATHS, PROJECT, load_bundle, run_replay
from tests.support.golden import assert_golden, update_mode

pytestmark = [pytest.mark.golden, pytest.mark.integration]

#: Every file the report stage writes for this project.
EXPECTED_FILES = sorted({name for names in FORMAT_FILES.values() for name in names} | {"refs.corrected.bib"})


@pytest.fixture(scope="module")
def outcome() -> RunOutcome:
    return run_replay()


def test_every_format_produces_its_files(outcome: RunOutcome) -> None:
    assert sorted(outcome.outputs) == EXPECTED_FILES


def _recorded_interpreter() -> tuple[str, str] | None:
    """``(python, unicodedata)`` of the interpreter the golden files were written with."""
    path = EXPECTED_DIR / "report.json"
    if not path.is_file():
        return None
    versions = json.loads(path.read_bytes())["manifest"]["versions"]
    return versions["python"], versions["unicodedata"]


@pytest.mark.parametrize("name", EXPECTED_FILES)
def test_output_is_byte_identical_to_golden(outcome: RunOutcome, name: str) -> None:
    # Every export names the interpreter that produced it, and results are promised equal only
    # within one interpreter version; other interpreters are covered by the remaining tests.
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


def test_run_covers_every_check_stage(outcome: RunOutcome) -> None:
    manifest = outcome.manifest
    assert manifest.command == "check"
    assert manifest.stages_run == COMMAND_STAGES["check"]
    assert manifest.as_of_date == AS_OF
    assert manifest.snapshot_id == load_bundle().manifest.snapshot_id
    assert sorted(a.path for a in manifest.inputs) == sorted(PATHS)
    assert manifest.style is not None and manifest.style.name == "plain"
    assert outcome.result.renders, "the replayed bibtex rendering is part of the run"
    assert outcome.result.metrics


def test_json_report_round_trips_to_the_run(outcome: RunOutcome) -> None:
    parsed = parse_json_report(outcome.outputs["report.json"])
    assert parsed.manifest.result_hash == outcome.result_hash
    assert parsed.result.content_hash() == outcome.result_hash
    assert b'"host"' not in outcome.outputs["report.json"]


def test_exports_carry_the_result_hash(outcome: RunOutcome) -> None:
    h = outcome.result_hash
    sarif = json.loads(outcome.outputs["report.sarif"])
    assert sarif["version"] == "2.1.0"
    assert sarif["runs"][0]["properties"]["citeproof/resultHash"] == h
    assert read_csv(outcome.outputs["issues.csv"]).comment("result_hash") == h
    assert f"# result_hash: {h}".encode() in outcome.outputs[DIFF_FILE]
    assert json.loads(outcome.outputs["suggestions.json"])["result_hash"] == h
    evidence = json.loads(outcome.outputs["evidence.json"])
    assert evidence["provenance"]["result_hash"] == h
    assert len(evidence["evidence"]) == len(outcome.evidence) > 0


def test_html_is_self_contained(outcome: RunOutcome) -> None:
    html = outcome.outputs["report.html"].decode("utf-8")
    assert "<script" not in html
    assert "http://" not in html.replace("http://www.w3.org", "")
    assert "<table" in html
    assert 'name="citeproof-result-hash"' in html or outcome.result_hash in html


def test_corrected_copy_leaves_the_input_untouched(outcome: RunOutcome) -> None:
    original = (PROJECT / "refs.bib").read_bytes()
    corrected = outcome.outputs["refs.corrected.bib"]
    # No correction of this run is approved or autofix: the copy equals the input and the
    # diff has the run header only.
    assert corrected == original
    assert b"\n--- a/" not in outcome.outputs[DIFF_FILE]
    assert all(c.mode.value != "autofix" and c.state.value != "approved" for c in outcome.result.corrections)


def test_replay_is_repeatable_in_process(outcome: RunOutcome) -> None:
    again = run_replay()
    assert again.result_hash == outcome.result_hash
    assert again.outputs == outcome.outputs
    stable = hashlib.sha256(canonical_dumps(stable_jsonable(again.report))).hexdigest()
    assert stable == hashlib.sha256(canonical_dumps(stable_jsonable(outcome.report))).hexdigest()


def test_no_misleading_registry_proposals(outcome: RunOutcome) -> None:
    """OpenAlex files the NeurIPS paper under its arXiv DOI and reports the venue in lower case:
    neither is proposed for the proceedings entry (CP-META-007 / CP-META-005)."""
    suggestions = json.loads(outcome.outputs["suggestions.json"])["suggestions"]
    proposed = [s["proposed_text"] for s in suggestions]
    assert "10.48550/arxiv.1706.03762" not in proposed
    assert "neural information processing systems" not in proposed
    for issue in outcome.result.issues:
        assert issue.expected != "neural information processing systems"
        if issue.rule_id == "CP-META-007":
            assert not (issue.expected or "").startswith("10.48550/")
