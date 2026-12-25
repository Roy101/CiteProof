"""The more-styles set (:mod:`citeproof_bench.devtools.more_styles`): house styles the list
grammars are not built on, over made-up works with their own vocabulary."""

from __future__ import annotations

import json
from pathlib import Path

from citeproof_bench.devtools import more_styles


def test_lists_are_made_up_and_deterministic() -> None:
    a = more_styles.build_lists(5, per_style=4)
    assert a == more_styles.build_lists(5, per_style=4)
    assert a != more_styles.build_lists(6, per_style=4)
    for lst in a:
        assert len(lst["lines"]) == len(lst["gold"]) <= 4
        assert all("\n" not in line for line in lst["lines"]), lst["style"]
        for gold in lst["gold"]:
            doi = gold["fields"].get("doi")
            assert doi is None or doi.startswith("10.9999/")


def test_the_command_writes_cells_in_the_stress_format(tmp_path: Path) -> None:
    assert more_styles.main(["--out", str(tmp_path), "--seed", "3", "--per-style", "2"]) == 0
    cells = json.loads((tmp_path / "cells.json").read_text(encoding="utf-8"))
    assert {c["part"] for c in cells} == {"more-styles"}
    assert {c["style"] for c in cells} <= set(more_styles.STYLES)
    assert all(0 < c["entries"] <= 2 for c in cells)
    assert (tmp_path / "findings.jsonl").exists()
