"""Shared runs for the export tests: real pipeline runs over committed fixture projects.

* ``verify_fix``: a strict replay of the ``verify_bib`` snapshot with the ``fix`` command (40
  entries, every verdict, autofix and suggest corrections);
* ``latex_planted`` and ``pdf_numeric``: offline ``fix`` runs over the manuscript consistency
  projects (``.tex`` + ``.bib`` + ``.bbl``, and a PDF alone);
* ``pdf_tex``: an offline ``fix`` run over the PDF + ``.tex`` + ``.bib`` project;
* ``dedupe``: the duplicate project (key migrations).
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, RunOptions, StyleConfig
from citeproof.model.enums import RunMode
from citeproof.model.manifest import AnalysisResult, Report
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.wiring import ReplayInput
from tests.golden.verify_bib.scenario import AS_OF, BIB, GOLDEN_DIR, START, load_bundle
from tests.integration.style_compare.helpers import pipeline

ROOT = Path(__file__).resolve().parents[3]
CONSISTENCY = ROOT / "tests" / "golden" / "consistency"
DEDUPE = ROOT / "tests" / "golden" / "dedupe" / "project"
PDF_TEX = ROOT / "tests" / "golden" / "extract_pdf_tex" / "project"
CORRECTIONS_GOLDEN = ROOT / "tests" / "golden" / "corrections" / "expected" / "refs.corrected.bib"
VERIFY_BIB = GOLDEN_DIR / BIB


@dataclass(frozen=True)
class Project:
    """A finished run and the directory holding its inputs."""

    report: Report
    root: Path

    def sources(self) -> dict[str, bytes]:
        """artifact_id -> input bytes."""
        return {a.artifact_id: (self.root / a.path).read_bytes() for a in self.report.manifest.inputs}


def with_result(report: Report, **updates: Any) -> Report:
    """``report`` with some result collections replaced (hash and manifest kept consistent).

    Replacing the issues also drops the suggestions the run derived from the old issues."""
    if "issues" in updates:
        updates.setdefault("suggestions", ())
    result = AnalysisResult.model_validate(report.result.model_copy(update=updates).model_dump(by_alias=True))
    manifest = report.manifest.model_copy(update={"result_hash": result.content_hash()})
    return Report(manifest=manifest, result=result, rules=report.rules)


def _copy(src: Path, dst: Path, names: Sequence[str]) -> None:
    for name in names:
        shutil.copy(src / name, dst / name)


@pytest.fixture(scope="session")
def verify_fix() -> Project:
    bundle = load_bundle()
    options = RunOptions(
        command="fix",
        mode=RunMode.REPLAY,
        snapshot=bundle.manifest.snapshot_id,
        strict_replay=True,
        as_of=AS_OF,
        dry_run=True,
    )
    clock = FakeClock(START)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(GOLDEN_DIR),
        replay=ReplayInput(manifest=bundle.manifest, source=bundle),
    )
    outcome = run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)
    return Project(outcome.report, GOLDEN_DIR)


@pytest.fixture(scope="session")
def latex_planted(tmp_path_factory: pytest.TempPathFactory) -> Project:
    root = tmp_path_factory.mktemp("latex_planted")
    names = ("paper.tex", "refs.bib", "paper.bbl")
    _copy(CONSISTENCY / "latex_planted", root, names)
    return Project(pipeline(root, names, command="fix").report, root)


@pytest.fixture(scope="session")
def pdf_numeric(tmp_path_factory: pytest.TempPathFactory) -> Project:
    root = tmp_path_factory.mktemp("pdf_numeric")
    names = ("numeric_planted.pdf",)
    _copy(CONSISTENCY / "pdf", root, names)
    return Project(pipeline(root, names, command="fix").report, root)


@pytest.fixture(scope="session")
def pdf_tex(tmp_path_factory: pytest.TempPathFactory) -> Project:
    root = tmp_path_factory.mktemp("pdf_tex")
    names = ("paper.pdf", "paper.tex", "refs.bib")
    _copy(PDF_TEX, root, names)
    return Project(pipeline(root, names, command="fix").report, root)


@pytest.fixture(scope="session")
def dedupe(tmp_path_factory: pytest.TempPathFactory) -> Project:
    root = tmp_path_factory.mktemp("dedupe")
    names = ("paper.tex", "refs.bib")
    _copy(DEDUPE, root, names)
    return Project(pipeline(root, names, command="dedupe").report, root)


def styled_pdf_run(root: Path, name: str, style: str) -> RunOutcome:
    """An offline ``fix`` run over one consistency PDF with a configured style."""
    _copy(CONSISTENCY / "pdf", root, (name,))
    return pipeline(root, (name,), command="fix", config=CiteProofConfig(style=StyleConfig(style=style)))
