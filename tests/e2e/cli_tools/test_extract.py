"""``citeproof extract``: PDF and ``.bbl`` reference lists as annotated BibTeX, split by
``--min-confidence`` into ``extracted.bib`` and ``review-required.bib`` (nothing dropped)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from citeproof.formats.bibtex.reader import read_bib
from citeproof.report.bib_exports import CONFIDENCE_FIELD, extracted_entries
from tests.e2e.cli_tools.helpers import EXPECTED, ROOT, copy_project, isolated_env, outputs, run_cli, tree
from tests.integration.style_compare.helpers import pipeline
from tests.support.golden import assert_golden

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

PDF_DIR = ROOT / "tests" / "fixtures" / "pdf"
BBL_DIR = ROOT / "tests" / "fixtures" / "bbl"
_KEY = re.compile(r"^@(\w+)\{([^,]+),", re.MULTILINE)


def _keys(data: bytes) -> list[str]:
    """Keys of the real entries (``@comment`` blocks excluded), via the project's own reader."""
    read = read_bib(data, artifact_id="0" * 64, path="x.bib")
    return [r.key or "" for r in read.records]


@pytest.fixture(scope="module")
def chicago(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    tmp = tmp_path_factory.mktemp("chicago")
    project = copy_project(PDF_DIR, tmp / "project", ["chicago.pdf"])
    done = run_cli(["extract", "chicago.pdf"], cwd=project, env=isolated_env(tmp / "home"))
    assert done.code == 0, done.stdout + done.stderr
    return project, tmp


def test_pdf_extraction_matches_the_golden_files(chicago: tuple[Path, Path]) -> None:
    project, _ = chicago
    written = outputs(project / "citeproof-out")
    assert sorted(written) == ["extracted.bib", "review-required.bib"]
    assert_golden(written["extracted.bib"], EXPECTED / "extract_pdf" / "extracted.bib")
    assert_golden(written["review-required.bib"], EXPECTED / "extract_pdf" / "review-required.bib")


def test_pdf_extraction_drops_no_entry_and_parses(chicago: tuple[Path, Path], tmp_path: Path) -> None:
    project, _ = chicago
    written = outputs(project / "citeproof-out")
    kept, review = _keys(written["extracted.bib"]), _keys(written["review-required.bib"])
    copy_project(PDF_DIR, tmp_path, ["chicago.pdf"])
    expected = [
        e.key for e in extracted_entries(pipeline(tmp_path, ["chicago.pdf"], command="extract").report)
    ]
    assert len(kept) + len(review) == len(expected) == 7
    assert sorted(kept + review) == sorted(expected)
    assert review, "the chicago fixture has entries below medium confidence"
    for data in written.values():
        text = data.decode("utf-8")
        assert text.count(CONFIDENCE_FIELD + " = {") == len(_keys(data))
    review_text = written["review-required.bib"].decode("utf-8")
    assert "selection: entries below medium confidence" in review_text
    for level in re.findall(r"x-citeproof-confidence = \{(\w+)\}", review_text):
        assert level in ("low", "unknown")


def test_pdf_summary(chicago: tuple[Path, Path]) -> None:
    project, tmp = chicago
    done = run_cli(["extract", "chicago.pdf", "--no-color"], cwd=project, env=isolated_env(tmp / "home"))
    assert done.code == 0
    assert "Extracted 7 references" in done.stdout
    assert "5 at or above 'medium' confidence" in done.stdout
    assert "2 below 'medium'" in done.stdout
    assert "not verified" in done.stderr


def test_min_confidence_moves_entries_without_dropping_any(tmp_path: Path) -> None:
    project = copy_project(PDF_DIR, tmp_path / "project", ["chicago.pdf"])
    env = isolated_env(tmp_path / "home")
    done = run_cli(["extract", "chicago.pdf", "--min-confidence", "exact"], cwd=project, env=env)
    assert done.code == 0, done.stderr
    written = outputs(project / "citeproof-out")
    assert _keys(written["extracted.bib"]) == []
    assert len(_keys(written["review-required.bib"])) == 7
    done = run_cli(["extract", "chicago.pdf", "--min-confidence", "unknown"], cwd=project, env=env)
    assert done.code == 0, done.stderr
    written = outputs(project / "citeproof-out")
    assert len(_keys(written["extracted.bib"])) == 7
    assert _keys(written["review-required.bib"]) == []


def test_bbl_extraction_matches_the_golden_files(tmp_path: Path) -> None:
    project = tmp_path / "project"
    copy_project(BBL_DIR / "handwritten", project, ["manual.bbl"])
    copy_project(BBL_DIR / "bibtex", project, ["plain.bbl"])
    done = run_cli(["extract", "manual.bbl", "plain.bbl"], cwd=project, env=isolated_env(tmp_path / "home"))
    assert done.code == 0, done.stderr
    written = outputs(project / "citeproof-out")
    assert_golden(written["extracted.bib"], EXPECTED / "extract_bbl" / "extracted.bib")
    assert_golden(written["review-required.bib"], EXPECTED / "extract_bbl" / "review-required.bib")
    assert len(_keys(written["extracted.bib"])) + len(_keys(written["review-required.bib"])) == 7


def test_dry_run_prints_the_bibtex_and_writes_nothing(tmp_path: Path) -> None:
    project = copy_project(PDF_DIR, tmp_path / "project", ["chicago.pdf"])
    before = tree(project)
    done = run_cli(["extract", "chicago.pdf", "--dry-run"], cwd=project, env=isolated_env(tmp_path / "home"))
    assert done.code == 0, done.stderr
    assert tree(project) == before
    assert done.stdout.startswith("@comment{CiteProof extracted bibliography")
    assert len(_keys(done.stdout.encode("utf-8"))) == 7
    assert "Nothing written (--dry-run)" in done.stderr


def test_extra_report_formats(tmp_path: Path) -> None:
    project = copy_project(PDF_DIR, tmp_path / "project", ["chicago.pdf"])
    done = run_cli(
        ["extract", "chicago.pdf", "--format", "json,csv"], cwd=project, env=isolated_env(tmp_path / "home")
    )
    assert done.code == 0, done.stderr
    written = outputs(project / "citeproof-out")
    assert {"extracted.bib", "review-required.bib", "report.json", "references.csv"} <= set(written)


def test_a_pdf_without_text_is_an_input_error(tmp_path: Path) -> None:
    project = copy_project(PDF_DIR, tmp_path / "project", ["image_only.pdf"])
    done = run_cli(["extract", "image_only.pdf"], cwd=project, env=isolated_env(tmp_path / "home"))
    assert done.code == 3
    assert "no reference list was found in image_only.pdf" in done.stderr
    assert "text layer" in done.stderr
    assert not (project / "citeproof-out").exists()


def test_bad_level_and_source_formats_are_usage_errors(tmp_path: Path) -> None:
    project = copy_project(PDF_DIR, tmp_path / "project", ["chicago.pdf"])
    env = isolated_env(tmp_path / "home")
    done = run_cli(["extract", "chicago.pdf", "--min-confidence", "great"], cwd=project, env=env)
    assert done.code == 2
    assert "use one of exact, high, medium, low, unknown" in done.stderr
    done = run_cli(["extract", "chicago.pdf", "--format", "diff"], cwd=project, env=env)
    assert done.code == 2
    assert "citeproof check" in done.stderr
