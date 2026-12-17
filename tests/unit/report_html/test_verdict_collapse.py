"""The summary's Verdicts table gives a row only to verdicts that occur; the others share one
"None:" line."""

from __future__ import annotations

import re

from tests.unit.report_html.helpers import render
from tests.unit.report_html.sample import sample_report


def _verdict_table(text: str) -> str:
    start = text.index("<caption>Verdicts</caption>")
    return text[start : text.index("</table>", start)]


def test_zero_verdicts_are_collapsed_into_one_line() -> None:
    table = _verdict_table(render(sample_report()).decode("utf-8"))
    rows = re.findall(r'<td class="mono">([A-Z_]+)</td>', table)
    assert rows == ["VERIFIED_WITH_CORRECTIONS", "VERIFIED", "UNVERIFIED", "NOT_CHECKED"]
    assert 'class="num zero">0<' not in table
    line = re.findall(r'<tr class="findings-none" data-none-count="(\d+)">(.*?)</tr>', table)
    assert len(line) == 1
    count, cell = line[0]
    assert count == "7"
    assert (
        '<span class="none-line"><strong>None:</strong> Likely fabricated, Identifier points elsewhere,'
        in cell
    )
    assert cell.endswith("Metadata mismatch and Unresolved.</span></td>")
    assert cell.index("Ambiguous") < cell.index("Metadata mismatch") < cell.index("Unresolved")


def test_collapsed_line_is_deterministic() -> None:
    assert render(sample_report()) == render(sample_report())


def test_upload_folder_is_left_out_of_displayed_paths() -> None:
    from citeproof.model.location import SourceLocation
    from citeproof.report.html_report import FILTERS, display_path, format_location

    assert display_path("uploads/8e81ab0a66fd3f99/refs.bib") == "refs.bib"
    assert display_path("uploads/8e81ab0a66fd3f99/sub/paper.tex") == "sub/paper.tex"
    assert display_path("uploads/notanid/refs.bib") == "uploads/notanid/refs.bib"
    assert (
        display_path("paper/uploads/8e81ab0a66fd3f99/refs.bib") == "paper/uploads/8e81ab0a66fd3f99/refs.bib"
    )
    assert display_path(None) == ""
    assert FILTERS["display_path"] is display_path
    loc = SourceLocation(path="uploads/8e81ab0a66fd3f99/paper.tex", line=10, column=60)
    assert format_location(loc) == "paper.tex:10:60"


def test_a_finding_whose_issues_are_all_suppressed_is_not_called_none() -> None:
    from citeproof.report.html_report import FindingRow, collapse_findings

    def row(code: str, count: int, suppressed: int = 0, stage: str = "rules") -> FindingRow:
        return FindingRow(code, code, "error", count, "x", "", (), stage, suppressed)

    rows = (row("cited_missing", 0, 1), row("uncited", 0), row("retracted", 0, stage="verdict"))
    shown, none_text, unchecked, codes = collapse_findings(rows, ("rules",))
    assert shown == ()
    assert none_text == (
        "No uncited references. Only suppressed findings: cited keys missing from the bibliography (1)."
    )
    assert "no cited keys" not in none_text.lower()
    assert unchecked == "Not checked by this command: retracted or withdrawn works."
    assert codes == "cited_missing uncited retracted"
