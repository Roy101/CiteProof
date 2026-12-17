"""Golden manuscript consistency: offline ``fix`` runs (every fact-producing stage, the real
sandboxed style run for the style facts, one rule pass) over planted and clean projects.

See ``NOTE.md`` for the planted problems. Rewrite the expected files with
``CITEPROOF_UPDATE_GOLDEN=1`` and review the diff.
"""

from __future__ import annotations

import shutil
from collections import Counter
from pathlib import Path
from typing import Any, ClassVar

import pytest

from citeproof.config.models import CiteProofConfig, StyleConfig
from citeproof.model.base import canonical_dumps
from citeproof.model.issue import Issue
from citeproof.pipeline.orchestrator import RunOutcome
from tests.integration.style_compare.helpers import pipeline
from tests.support.golden import assert_golden

GOLDEN_DIR = Path(__file__).resolve().parent
EXPECTED = GOLDEN_DIR / "expected"
PREFIXES = (
    "CP-CONS-",
    "CP-COV-",
    "CP-STYLE-002",
    "CP-STYLE-006",
    "CP-STYLE-007",
    "CP-STYLE-008",
    "CP-STYLE-009",
)

PROJECTS: dict[str, tuple[tuple[str, ...], str | None]] = {
    "latex_planted": (("paper.tex", "refs.bib", "paper.bbl"), None),
    "latex_numeric": (("paper.tex",), None),
    "pdf_numeric": (("numeric_planted.pdf",), "unsrt"),
    "pdf_authoryear": (("authoryear_planted.pdf",), "plainnat"),
    "clean": (("paper.tex", "refs.bib", "paper.bbl"), None),
}


def _source(name: str) -> Path:
    return GOLDEN_DIR / ("pdf" if name.startswith("pdf_") else name)


def run(tmp: Path, name: str, *, edit: dict[str, str] | None = None) -> RunOutcome:
    paths, style = PROJECTS[name]
    for path in paths:
        shutil.copy(_source(name) / path, tmp / path)
    for path, text in (edit or {}).items():
        (tmp / path).write_text(text, encoding="utf-8")
    config = CiteProofConfig(style=StyleConfig(style=style)) if style else CiteProofConfig()
    return pipeline(tmp, paths, command="fix", config=config)


def relevant(outcome: RunOutcome) -> list[Issue]:
    return [i for i in outcome.result.issues if i.rule_id.startswith(PREFIXES)]


def stable_view(outcome: RunOutcome) -> list[dict[str, Any]]:
    return [
        {
            "rule_id": i.rule_id,
            "key": i.key,
            "message": i.message,
            "page": i.location.pdf_page if i.location is not None else None,
            "expected": i.expected,
            "identity": i.fingerprints.identity,
        }
        for i in relevant(outcome)
    ]


def counts(outcome: RunOutcome) -> dict[str, int]:
    return dict(sorted(Counter(i.rule_id for i in relevant(outcome)).items()))


class TestConsistencyGolden:
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [
        pytest.mark.golden,
        pytest.mark.integration,
        pytest.mark.tex,
        pytest.mark.sandbox,
    ]

    @pytest.mark.parametrize("name", sorted(PROJECTS))
    def test_expected_output(self, tmp_path: Path, name: str) -> None:
        assert_golden(canonical_dumps(stable_view(run(tmp_path, name))), EXPECTED / f"{name}.json")

    def test_planted_latex(self, tmp_path: Path) -> None:
        assert counts(run(tmp_path, "latex_planted")) == {
            "CP-CONS-001": 2,
            "CP-CONS-002": 1,
            "CP-CONS-003": 2,
            "CP-CONS-004": 1,
            "CP-CONS-006": 1,
            "CP-CONS-007": 1,
            "CP-CONS-008": 4,
            "CP-COV-001": 1,
            "CP-COV-002": 1,
        }

    def test_planted_numeric_latex(self, tmp_path: Path) -> None:
        assert counts(run(tmp_path, "latex_numeric")) == {
            "CP-STYLE-002": 1,
            "CP-STYLE-006": 1,
            "CP-STYLE-007": 1,
        }

    def test_planted_pdfs(self, tmp_path: Path) -> None:
        (tmp_path / "n").mkdir()
        numeric = run(tmp_path / "n", "pdf_numeric")
        assert counts(numeric) == {"CP-COV-002": 1, "CP-STYLE-002": 1, "CP-STYLE-009": 1}
        pages = {i.rule_id: i.location.pdf_page for i in relevant(numeric) if i.location is not None}
        assert pages == {"CP-COV-002": 2, "CP-STYLE-002": 1, "CP-STYLE-009": 1}
        (tmp_path / "a").mkdir()
        author_year = run(tmp_path / "a", "pdf_authoryear")
        # an unlabelled author-year list cannot attach citations reliably: no uncited claim
        assert counts(author_year) == {
            "CP-CONS-004": 1,
            "CP-COV-001": 1,
            "CP-STYLE-007": 1,
            "CP-STYLE-008": 2,
        }

    def test_clean_project_reports_nothing(self, tmp_path: Path) -> None:
        assert counts(run(tmp_path, "clean")) == {}

    def test_identities_survive_an_added_citation(self, tmp_path: Path) -> None:
        """Adding a citation elsewhere in the manuscript leaves every issue identity unchanged."""
        (tmp_path / "before").mkdir()
        (tmp_path / "after").mkdir()
        before = run(tmp_path / "before", "latex_planted")
        tex = (GOLDEN_DIR / "latex_planted" / "paper.tex").read_text(encoding="utf-8")
        edited = tex.replace(
            "\\begin{document}\n",
            "\\begin{document}\nAn early remark \\citep{lecun2015deep,missing2020key}.\n",
        )
        assert edited != tex
        after = run(tmp_path / "after", "latex_planted", edit={"paper.tex": edited})
        ids_before = {i.fingerprints.identity for i in relevant(before)}
        ids_after = {i.fingerprints.identity for i in relevant(after)}
        assert ids_before <= ids_after
        # the added citation of the missing key is one new issue, nothing else changes
        assert Counter(i.rule_id for i in relevant(after) if i.fingerprints.identity not in ids_before) == {
            "CP-COV-001": 1
        }

    def test_runs_are_deterministic(self, tmp_path: Path) -> None:
        (tmp_path / "one").mkdir()
        (tmp_path / "two").mkdir()
        first = run(tmp_path / "one", "latex_planted")
        second = run(tmp_path / "two", "latex_planted")
        assert first.result_hash == second.result_hash
