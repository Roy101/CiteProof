"""Format selection of the report stage and the checks on the input bytes it is given."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.core.rules.checks import builtin_registry
from citeproof.errors import InternalError, UsageError
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.orchestrator import RunOutcome
from citeproof.pipeline.stages import report as report_stage
from citeproof.pipeline.stages.report import (
    ALIASES,
    FORMAT_FILES,
    FORMATS,
    ReportIn,
    expand_formats,
    output_directory,
)
from citeproof.pipeline.wiring import load_relevance_table
from citeproof.plugins import PluginSet
from citeproof.report.sarif_validate import SarifValidationError
from tests.golden.full_check.scenario import PROJECT, run_replay
from tests.integration.report_stage.helpers import verify_check

pytestmark = pytest.mark.integration


def _ctx() -> RunContext:
    return RunContext(
        config=CiteProofConfig(),
        options=RunOptions(command="check"),
        as_of_date="2026-12-11",
        checks=builtin_registry(),
        plugins=PluginSet(),
        relevance=load_relevance_table(),
    )


@pytest.fixture(scope="module")
def full() -> RunOutcome:
    return run_replay()


# --------------------------------------------------------------------------- format names
def test_expand_formats_keeps_the_canonical_order() -> None:
    assert expand_formats(["html", "json"]) == ("json", "html")
    assert expand_formats(["all"]) == FORMATS
    assert expand_formats([" BIB ", "diff", "bib-review"]) == (
        "bib-corrected",
        "bib-extracted",
        "bib-review",
        "diff",
    )
    assert expand_formats(["json", "", "json"]) == ("json",)
    assert expand_formats([]) == ()


def test_every_alias_names_known_formats() -> None:
    for names in ALIASES.values():
        assert set(names) <= set(FORMATS)
    assert set(FORMAT_FILES) == set(FORMATS)


def test_unknown_format_is_a_usage_error() -> None:
    with pytest.raises(UsageError, match=r"unknown report format.*xml"):
        expand_formats(["json", "xml"])


def test_unknown_format_fails_the_run() -> None:
    with pytest.raises(UsageError, match="docx"):
        verify_check(("json", "docx"))


# --------------------------------------------------------------------------- outputs
def test_default_configuration_gives_the_json_report() -> None:
    assert CiteProofConfig().report.formats == ("json",)
    out = verify_check(CiteProofConfig().report.formats)
    assert sorted(out.outputs) == ["evidence.json", "report.json"]
    assert json.loads(out.outputs["report.json"])["manifest"]["result_hash"] == out.result_hash


@pytest.mark.parametrize("fmt", [f for f in FORMATS if f != "bib-corrected"])
def test_each_format_gives_exactly_its_files(full: RunOutcome, fmt: str) -> None:
    inp = ReportIn(full.report, (fmt,), sources=_sources(full), evidence=full.evidence)
    out = report_stage.run(_ctx(), inp).outputs
    assert sorted(out) == sorted(FORMAT_FILES[fmt])
    for name in out:
        assert out[name] == full.outputs[name], name


def test_bib_corrected_gives_one_copy_per_bib_input(full: RunOutcome) -> None:
    out = report_stage.run(_ctx(), ReportIn(full.report, ("bib-corrected",), sources=_sources(full))).outputs
    assert sorted(out) == ["refs.corrected.bib"]


def test_outputs_are_sorted_by_name(full: RunOutcome) -> None:
    assert list(full.outputs) == sorted(full.outputs)


def test_stage_output_does_not_depend_on_format_order(full: RunOutcome) -> None:
    a = report_stage.run(_ctx(), ReportIn(full.report, ("html", "csv", "json"), sources=_sources(full)))
    b = report_stage.run(_ctx(), ReportIn(full.report, ("json", "csv", "html"), sources=_sources(full)))
    assert a.outputs == b.outputs


def _sources(outcome: RunOutcome) -> dict[str, bytes]:
    return {a.artifact_id: (PROJECT / a.path).read_bytes() for a in outcome.manifest.inputs}


# --------------------------------------------------------------------------- input bytes
def test_changed_input_bytes_are_refused(full: RunOutcome) -> None:
    sources = _sources(full)
    bib = next(a for a in full.manifest.inputs if a.path == "refs.bib")
    sources[bib.artifact_id] = sources[bib.artifact_id] + b"\n"
    with pytest.raises(InternalError, match=r"refs\.bib"):
        report_stage.run(_ctx(), ReportIn(full.report, ("json",), sources=sources))


def test_corrected_copy_needs_the_bib_bytes(full: RunOutcome) -> None:
    with pytest.raises(InternalError, match=r"refs\.bib"):
        report_stage.run(_ctx(), ReportIn(full.report, ("bib-corrected",)))
    with pytest.raises(InternalError, match=r"refs\.bib"):
        report_stage.run(_ctx(), ReportIn(full.report, ("diff",)))
    # Formats that do not need the input bytes work without them.
    out = report_stage.run(_ctx(), ReportIn(full.report, ("bib-extracted", "suggestions")))
    assert "extracted.bib" in out.outputs


def test_invalid_sarif_is_never_returned(full: RunOutcome, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(report_stage, "to_sarif", lambda report: b'{"version": "2.1.0", "runs": [{}]}\n')
    with pytest.raises(SarifValidationError):
        report_stage.run(_ctx(), ReportIn(full.report, ("sarif",)))
    unchecked = report_stage.run(_ctx(), ReportIn(full.report, ("sarif",), validate_sarif=False))
    assert unchecked.outputs["report.sarif"].startswith(b'{"version"')


def test_output_directory_is_relative_to_the_project_root(tmp_path: Path) -> None:
    assert output_directory(CiteProofConfig(), tmp_path) == tmp_path / "citeproof-out"
    absolute = tmp_path / "elsewhere"
    cfg = CiteProofConfig.model_validate({"report": {"output_dir": str(absolute)}})
    assert output_directory(cfg, tmp_path / "project") == absolute
