"""The unseen-shapes stress set (:mod:`citeproof_bench.devtools.unseen`)."""

from __future__ import annotations

import json
from pathlib import Path

from citeproof_bench.devtools import unseen


def test_works_are_made_up_and_deterministic() -> None:
    a = unseen.make_works(20, "s")
    assert a == unseen.make_works(20, "s")
    assert a != unseen.make_works(20, "t")
    assert all(w.doi is None or w.doi.startswith("10.9999/") for w in a)


def test_every_style_renders_every_work_on_one_line() -> None:
    works = unseen.make_works(10, "render")
    for style, (render, _) in unseen.STYLES.items():
        for w in works:
            body = render(w)
            assert "\n" not in body and str(w.year) in body, style


def test_layouts_hold_the_same_references(tmp_path: Path) -> None:
    works = unseen.make_works(4, "layout")
    texts = {layout: unseen._assemble("apa6", works, layout) for layout in unseen.LAYOUTS}
    for text, spans in texts.values():
        assert [w.key for w, _, _ in spans] == [w.key for w in works]
        for w, start, end in spans:
            assert " ".join(text[start:end].split()).startswith(w.persons[0][0])


def test_the_command_writes_cells_in_the_stress_format(tmp_path: Path) -> None:
    assert unseen.main(["--out", str(tmp_path), "--per-style", "4"]) == 0
    cells = json.loads((tmp_path / "cells.json").read_text(encoding="utf-8"))
    assert {c["part"] for c in cells} == {"unseen-shapes"}
    assert len(cells) == len(unseen.STYLES) * len(unseen.LAYOUTS)
    assert all(c["entries"] == 4 for c in cells)
