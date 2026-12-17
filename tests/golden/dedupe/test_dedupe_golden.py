"""Golden duplicate detection over a planted bibliography and manuscript.

See ``NOTE.md`` for the inputs. Rewrite with ``CITEPROOF_UPDATE_GOLDEN=1`` and review the diff.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, ClassVar

import pytest

from citeproof.model.base import canonical_dumps, export_jsonable
from citeproof.pipeline.orchestrator import RunOutcome
from tests.integration.style_compare.helpers import pipeline
from tests.support.golden import assert_golden

GOLDEN_DIR = Path(__file__).resolve().parent
PROJECT = GOLDEN_DIR / "project"
EXPECTED = GOLDEN_DIR / "expected" / "dedupe.json"
PATHS = ("paper.tex", "refs.bib")


def run(tmp: Path) -> RunOutcome:
    for name in PATHS:
        shutil.copy(PROJECT / name, tmp / name)
    return pipeline(tmp, PATHS, command="dedupe")


def stable_view(outcome: RunOutcome) -> dict[str, Any]:
    result = outcome.result
    mmap = result.key_migration_map
    return {
        "groups": [export_jsonable(g) for g in result.duplicate_groups],
        "related_links": [export_jsonable(li) for li in result.related_links],
        "key_migration_map": export_jsonable(mmap) if mmap is not None else None,
        "key_renames": [export_jsonable(r) for r in result.key_renames],
        "issues": [
            {"rule_id": i.rule_id, "key": i.key, "message": i.message}
            for i in result.issues
            if i.rule_id.startswith("CP-DUP-")
        ],
    }


def _keys(view: dict[str, Any]) -> list[list[str]]:
    return sorted(sorted(m["key"] for m in g["members"]) for g in view["groups"])


class TestDedupeGolden:
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [pytest.mark.golden, pytest.mark.integration]

    def test_expected_output(self, tmp_path: Path) -> None:
        assert_golden(canonical_dumps(stable_view(run(tmp_path))), EXPECTED)

    def test_planted_cases(self, tmp_path: Path) -> None:
        outcome = run(tmp_path)
        view = stable_view(outcome)
        assert _keys(view) == [
            ["HeZRS16", "he2016deep"],
            ["beethovenL", "vanbeethoven"],
            ["doe2020a", "doe2020b"],
            ["sparseY", "sparseZ"],
        ]
        kinds = sorted(li["kind"] for li in view["related_links"])
        assert kinds == ["erratum", "extended_version", "preprint_of", "preprint_of"]
        renames = view["key_renames"]
        assert [(r["from_key"], r["to_key"]) for r in renames] == [("doe2020b", "doe2020b_2")]
        moves = [(m["from"], m["to"]) for m in view["key_migration_map"]["migrations"]]
        assert ("he2016deep", "HeZRS16") in moves
        assert not any("sparseX" in pair for pair in moves)
        assert len(outcome.result.records) == 16

    def test_two_runs_are_identical(self, tmp_path: Path) -> None:
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir()
        b.mkdir()
        first, second = run(a), run(b)
        assert first.result_hash == second.result_hash
        assert canonical_dumps(stable_view(first)) == canonical_dumps(stable_view(second))
