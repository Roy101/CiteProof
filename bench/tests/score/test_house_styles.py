"""The house-styles set (:mod:`citeproof_bench.devtools.house_styles`)."""

from __future__ import annotations

import json
from pathlib import Path

from citeproof_bench.devtools import house_styles


def test_lists_are_made_up_and_deterministic() -> None:
    a = house_styles.build_lists(5, per_style=6)
    assert a == house_styles.build_lists(5, per_style=6)
    assert a != house_styles.build_lists(6, per_style=6)
    for lst in a:
        assert len(lst["lines"]) == len(lst["gold"]) <= 6
        for gold in lst["gold"]:
            doi = gold["fields"]["doi"]
            assert doi is None or doi.startswith("10.9999/")


def test_every_line_is_one_reference() -> None:
    for lst in house_styles.build_lists(3, per_style=8):
        assert all("\n" not in line for line in lst["lines"]), lst["style"]


def test_the_command_writes_cells_in_the_stress_format(tmp_path: Path) -> None:
    assert house_styles.main(["--out", str(tmp_path), "--seed", "3", "--per-style", "3"]) == 0
    cells = json.loads((tmp_path / "cells.json").read_text(encoding="utf-8"))
    assert {c["part"] for c in cells} == {"house-styles"}
    assert len(cells) == len(house_styles.STYLES)
    assert all(0 < c["entries"] <= 3 for c in cells)
