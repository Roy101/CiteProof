"""Golden style comparison: three planted formatting errors in a ``.bbl`` against unsrt.

See ``NOTE.md`` for the inputs. Rewrite with ``CITEPROOF_UPDATE_GOLDEN=1`` and review the diff.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, ClassVar

import pytest

from citeproof.model.base import canonical_dumps
from citeproof.pipeline.orchestrator import RunOutcome
from tests.integration.style_compare.helpers import pipeline
from tests.support.golden import assert_golden

GOLDEN_DIR = Path(__file__).resolve().parent
PROJECT = GOLDEN_DIR / "project"
EXPECTED = GOLDEN_DIR / "expected" / "style_compare.json"
PATHS = ("paper.aux", "paper.bbl", "refs.bib")
PLANTED = ("he2016deep", "jumper2021highly", "vaswani2017attention")


def run(tmp: Path) -> RunOutcome:
    for name in PATHS:
        shutil.copy(PROJECT / name, tmp / name)
    return pipeline(tmp, PATHS)


def stable_view(outcome: RunOutcome) -> dict[str, Any]:
    result = outcome.result
    renders = [
        {
            "status": r.status.value,
            "style": r.style.model_dump(mode="json"),
            "engine": r.engine.name if r.engine is not None else None,
            "entries": [e.model_dump(mode="json") for e in r.entries],
            "findings": [f.model_dump(mode="json") for f in r.findings],
        }
        for r in result.renders
    ]
    comparisons = [
        {
            "key": c.key,
            "link_method": c.link_method,
            "level": c.level,
            "expected": c.expected,
            "actual": c.actual,
            "token_ratio": c.token_ratio,
            "ops": [o.model_dump(mode="json") for o in c.ops],
        }
        for c in result.style_comparisons
    ]
    style_issues = [
        {
            "rule_id": i.rule_id,
            "key": i.key,
            "message": i.message,
            "path": i.location.path if i.location is not None else None,
        }
        for i in result.issues
        if i.rule_id.startswith("CP-STYLE-")
    ]
    return {"renders": renders, "comparisons": comparisons, "issues": style_issues}


class TestStyleCompareGolden:
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [
        pytest.mark.golden,
        pytest.mark.integration,
        pytest.mark.tex,
        pytest.mark.sandbox,
    ]

    def test_expected_output(self, tmp_path: Path) -> None:
        view = stable_view(run(tmp_path))
        assert_golden(canonical_dumps(view), EXPECTED)

    def test_planted_errors_are_the_only_findings(self, tmp_path: Path) -> None:
        view = stable_view(run(tmp_path))
        diff = [i for i in view["issues"] if i["rule_id"] == "CP-STYLE-001"]
        assert sorted(i["key"] for i in diff) == list(PLANTED)
        assert all(i["path"] == "paper.bbl" for i in diff)
        unequal = sorted(c["key"] for c in view["comparisons"] if c["token_ratio"] < 1)
        assert unequal == list(PLANTED)
        assert len(view["comparisons"]) == 16

    def test_two_runs_are_identical(self, tmp_path: Path) -> None:
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir()
        b.mkdir()
        first, second = run(a), run(b)
        assert first.result_hash == second.result_hash
        assert canonical_dumps(stable_view(first)) == canonical_dumps(stable_view(second))
