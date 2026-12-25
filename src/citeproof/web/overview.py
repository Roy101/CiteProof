"""What the run overview shows above its tables: the numbers board, the sentence beside it and
the one primary action.

The figures, the words and the choice of action are those of the static HTML report: this
module calls the same functions of :mod:`citeproof.report.html_report` and only supplies the
links of the web pages (the References page filtered by verdict, the Issues page filtered by
severity or rule), so the overview and the report always say the same about the same run.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from citeproof.report.html_report import (
    ERROR_FINDING_RULE,
    NOT_VERIFIED_CODE,
    BoardRow,
    FindingsFold,
    Headline,
    ReportView,
    board_rows,
    fold_findings,
    headline,
    primary_action,
)

__all__ = [
    "NOT_VERIFIED_CODE",
    "BoardRow",
    "FindingsFold",
    "Headline",
    "Overview",
    "build_overview",
    "fold_findings",
    "references_href",
]


def references_href(run_href: str, code: str) -> str:
    """The References page of a run filtered by one verdict code (a board row's link)."""
    return f"{run_href}/references?verdict={quote(code, safe='')}"


@dataclass(frozen=True, slots=True)
class Overview:
    """What the overview shows above its tables."""

    total: int
    title: str
    rows: tuple[BoardRow, ...]
    headline: Headline
    action: BoardRow | None
    verified: bool


def build_overview(view: ReportView, run_href: str) -> Overview:
    """The board, the sentence and the primary action of a run (``run_href`` is the URL of its
    overview page)."""
    total = len(view.publications)
    rows = board_rows(view.publications, lambda code: references_href(run_href, code))
    errors = view.severity_totals[0] if view.severity_totals else 0
    return Overview(
        total=total,
        title=view.board_title,
        rows=rows,
        headline=headline(rows, total, view.key_findings, errors, view.unreadable, view.no_doi),
        action=primary_action(
            rows,
            errors,
            f"{run_href}/issues?severity=error",
            view.key_findings,
            lambda code: f"{run_href}/issues?rule={quote(ERROR_FINDING_RULE[code], safe='')}",
        ),
        verified=view.ran("verdict"),
    )
