"""No cell of any exported CSV file reads as a spreadsheet formula: citation keys, file names,
cited keys and texts come from user files, so a cell starting with ``=``, ``+``, ``-``, ``@``,
a tab or a carriage return is prefixed with an apostrophe in every export."""

from __future__ import annotations

import csv
import io
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, ReportConfig, RunOptions
from citeproof.model.enums import RunMode
from citeproof.pipeline.orchestrator import Runtime, run_pipeline
from citeproof.report.csv_report import formula_guard

pytestmark = pytest.mark.integration

_FORMULA = ("=", "+", "-", "@", "\t", "\r")
_NUMBER = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")

BIB = r"""@article{+dupA, title = {Robust widget estimation}, author = {Doe, Jane}, year = {2020},
  journal = {Journal of Foo}, doi = {10.1000/w}}
@article{-2+3+cmd|calc!A0, title = {Robust widget estimation}, author = {Doe, J.}, year = {2020},
  journal = {Journal of Foo}, doi = {10.1000/w}}
"""
TEX = (
    "\\documentclass{article}\\begin{document}\n\\cite{+dupA} \\cite{-2+3+cmd|calc!A0}\n"
    "\\cite{+missing} \\cite{@SUM(1+1)}\n\\bibliography{-2+3+cmd}\\end{document}\n"
)


def test_formula_guard() -> None:
    assert formula_guard("=1+1") == "'=1+1"
    assert formula_guard("-2+3") == "'-2+3"
    assert formula_guard("@SUM(1)") == "'@SUM(1)"
    assert formula_guard("\tx") == "'\tx"
    assert formula_guard("-3") == "-3"
    assert formula_guard("-0.5") == "-0.5"
    assert formula_guard("he2016") == "he2016"


def test_no_exported_csv_cell_reads_as_a_formula(tmp_path: Path) -> None:
    (tmp_path / "-2+3+cmd.bib").write_text(BIB, encoding="utf-8")
    (tmp_path / "paper.tex").write_text(TEX, encoding="utf-8")
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    outcome = run_pipeline(
        ("-2+3+cmd.bib", "paper.tex"),
        config=CiteProofConfig(report=ReportConfig(formats=("all",))),
        options=RunOptions(command="check", mode=RunMode.OFFLINE, as_of="2026-01-01", dry_run=True),
        runtime=Runtime(clock=clock, sleeper=clock, project_root=str(tmp_path)),
    )
    csvs = {name: data for name, data in outcome.outputs.items() if name.endswith(".csv")}
    assert {"migration-map.csv", "suggestions.csv", "issues.csv", "references.csv", "duplicates.csv"} <= set(
        csvs
    )
    seen_guarded: set[str] = set()
    for name, data in sorted(csvs.items()):
        text = data.decode("utf-8")
        body = "".join(line for line in io.StringIO(text, newline="") if not line.startswith("#"))
        rows = list(csv.reader(io.StringIO(body, newline=""), strict=True))
        for row in rows[1:]:
            for cell in row:
                assert not (cell.startswith(_FORMULA) and not _NUMBER.fullmatch(cell)), (name, cell)
                if cell.startswith("'") and cell[1:2] in _FORMULA:
                    seen_guarded.add(name)
    assert {"migration-map.csv", "suggestions.csv", "issues.csv", "references.csv"} <= seen_guarded
