"""The shared building blocks of ``_macros/ui.html.j2``: state chips, the numbers board, the
primary action, the None line, breadcrumbs and tabs."""

from __future__ import annotations

import re
from typing import Any

import pytest

from citeproof.adapters.templates import template_environment
from citeproof.model.enums import Severity, Verdict
from citeproof.report.html_report import FILTERS
from tests.e2e.web_core.helpers import check_html


def render(source: str, **context: Any) -> str:
    env = template_environment()
    env.filters.update(FILTERS)
    template = env.from_string('{% import "_macros/ui.html.j2" as ui %}' + source)
    return template.render(**context)


def well_formed(html: str) -> None:
    checker = check_html(f'<!DOCTYPE html><html lang="en"><body>{html}</body></html>'.encode())
    assert checker.errors == [], checker.errors


#: A run of 40 publications, most serious first (the figures add up to the total).
ROWS = [
    {
        "kind": "error",
        "count": 2,
        "label": "Likely fabricated",
        "href": "r?v=LF",
        "action": "Review 2 likely fabricated references",
    },
    {
        "kind": "warning",
        "count": 1,
        "label": "Hybrid suspected",
        "href": "r?v=HS",
        "action": "Review 1 suspected hybrid",
    },
    {
        "kind": "warning",
        "count": 2,
        "label": "Metadata mismatch",
        "href": "r?v=MM",
        "action": "Review 2 mismatches",
    },
    {
        "kind": "fix",
        "count": 10,
        "label": "Verified with corrections",
        "href": "r?v=VC",
        "action": "Review 10 corrections",
        "note": "18 corrections",
    },
    {"kind": "ok", "count": 18, "label": "Verified", "href": "r?v=V"},
    {"kind": "neutral", "count": 7, "label": "Unverified", "href": "r?v=U"},
    {"kind": "neutral", "count": 0, "label": "Not checked", "href": "r?v=NC"},
]


# ----------------------------------------------------------------------------- chips
@pytest.mark.parametrize(
    ("verdict", "tone"),
    [
        (Verdict.LIKELY_FABRICATED, "error"),
        (Verdict.ID_POINTS_ELSEWHERE, "error"),
        (Verdict.HYBRID_SUSPECTED, "warning"),
        (Verdict.METADATA_MISMATCH, "warning"),
        (Verdict.IDENTIFIER_CONFLICT, "warning"),
        (Verdict.AMBIGUOUS, "warning"),
        (Verdict.VERIFIED_WITH_CORRECTIONS, "verified"),
        (Verdict.VERIFIED, "verified"),
        (Verdict.UNVERIFIED, "neutral"),
        (Verdict.UNRESOLVED, "neutral"),
        (Verdict.NOT_CHECKED, "neutral"),
    ],
)
def test_verdict_chips_carry_their_tone_their_verdict_and_their_words(verdict: Verdict, tone: str) -> None:
    html = render("{{ ui.verdict(v) }}", v=verdict)
    match = re.fullmatch(r'<span class="badge tone-(\w+)" data-verdict="(\w+)">([^<]+)</span>', html)
    assert match is not None, html
    assert match.group(1) == tone and match.group(2) == verdict.value
    assert match.group(3).strip()  # the state is always written as text


@pytest.mark.parametrize(
    ("severity", "tone"),
    [
        (Severity.ERROR, "error"),
        (Severity.WARNING, "warning"),
        (Severity.INFO, "info"),
        (Severity.OFF, "neutral"),
    ],
)
def test_severity_chips(severity: Severity, tone: str) -> None:
    html = render("{{ ui.severity(s) }}", s=severity)
    assert f'class="badge tone-{tone}"' in html and f'data-severity="{severity.value}"' in html


def test_chip_and_badge_render_the_same_markup() -> None:
    assert render('{{ ui.chip("corrected", "Verified with corrections") }}') == (
        '<span class="badge tone-corrected">Verified with corrections</span>'
    )
    assert render('{{ ui.badge("warning", "Warning", "w") }}') == (
        '<span class="badge tone-warning" data-state="w">Warning</span>'
    )
    assert render("{{ ui.verdict(none) }}") == '<span class="badge tone-neutral">Not verified</span>'


# ----------------------------------------------------------------------------- None line
def test_zero_findings_fold_into_one_none_line() -> None:
    html = render('{{ ui.none_line(["Retracted", "Uncited", "Duplicates"]) }}')
    assert html.strip() == (
        '<p class="none-line" data-none-count="3"><strong>None:</strong> Retracted, Uncited and Duplicates.</p>'
    )
    assert (
        render('{{ ui.none_line(["Retracted"]) }}').strip().endswith("<strong>None:</strong> Retracted.</p>")
    )
    assert render("{{ ui.none_line([]) }}").strip() == ""


def test_the_none_line_as_the_last_table_row() -> None:
    html = render('<table><tbody>{{ ui.none_line(["A", "B"], colspan=3) }}</tbody></table>')
    well_formed(html)
    assert '<tr class="findings-none" data-none-count="2"><td colspan="3">' in html
    assert "<strong>None:</strong> A and B." in html


# ----------------------------------------------------------------------------- numbers board
def test_the_numbers_board_shows_the_non_zero_rows_and_they_add_up_to_the_total() -> None:
    total = sum(r["count"] for r in ROWS)
    html = render('{{ ui.numbers_board("40 publications", rows, total) }}', rows=ROWS, total=total)
    well_formed(html)
    assert re.search(r'<section class="tally-col" aria-labelledby="board-title" data-total="40">', html)
    counts = [int(n) for n in re.findall(r'class="tally-row is-\w+" data-count="(\d+)"', html)]
    assert counts == [2, 1, 2, 10, 18, 7]  # the zero row is left out, the order kept
    assert sum(counts) == total
    figures = [int(n) for n in re.findall(r'<span class="tally-n">(\d+)</span>', html)]
    assert figures == counts
    kinds = re.findall(r'class="tally-row (is-\w+)"', html)
    assert kinds == ["is-error", "is-warning", "is-warning", "is-fix", "is-ok", "is-neutral"]
    # every figure sits next to its words and links to the filtered list
    assert (
        '<a href="r?v=LF"><span class="tally-n">2</span><span class="tally-label">Likely fabricated</span></a>'
        in html
    )
    assert '<span class="tally-note">18 corrections</span>' in html
    assert "Not checked" not in html


def test_the_strip_repeats_the_figures_and_is_hidden_from_assistive_technology() -> None:
    html = render('{{ ui.numbers_board("40 publications", rows, 40) }}', rows=ROWS)
    strip = re.search(
        r'<svg class="strip" viewBox="0 0 (\d+) 12"[^>]*aria-hidden="true"[^>]*>(.*?)</svg>', html, re.S
    )
    assert strip is not None and int(strip.group(1)) == 40
    rects = re.findall(r'<rect class="s-(\w+)" x="(\d+)" y="0" width="(\d+)"', strip.group(2))
    assert [(k, int(w)) for k, _, w in rects] == [
        ("error", 2),
        ("warning", 1),
        ("warning", 2),
        ("fix", 10),
        ("ok", 18),
        ("neutral", 7),
    ]
    xs = [int(x) for _, x, _ in rects]
    assert xs == [0, 2, 3, 5, 15, 33]
    assert "style=" not in html  # widths are SVG attributes, so the CSP needs no inline styles


def test_an_empty_run_has_a_board_title_and_no_rows() -> None:
    html = render('{{ ui.numbers_board("0 publications", [], 0) }}')
    well_formed(html)
    assert "tally-row" not in html and "<svg" not in html and "0 publications" in html


def test_rows_without_a_link_are_plain_text() -> None:
    rows = [{"kind": "ok", "count": 3, "label": "Verified"}]
    html = render('{{ ui.numbers_board("3 publications", rows, 3) }}', rows=rows)
    well_formed(html)
    assert "<a " not in html and '<span><span class="tally-n">3</span>' in html


# ----------------------------------------------------------------------------- primary action
def action_of(rows: list[dict[str, Any]], **kwargs: Any) -> str:
    return render("{{ ui.primary_action(rows, **kw) }}", rows=rows, kw=kwargs).strip()


def test_the_primary_action_follows_the_worst_finding() -> None:
    html = action_of(ROWS)
    assert html == (
        '<p class="primary-action"><a class="button primary" href="r?v=LF" data-kind="error">'
        "Review 2 likely fabricated references</a></p>"
    )
    # one action only, whatever the order of the rows
    assert action_of(list(reversed(ROWS))) == html
    assert html.count("<a ") == 1


def test_without_errors_the_action_goes_to_warnings_then_to_corrections() -> None:
    no_error = [r for r in ROWS if r["kind"] != "error"]
    assert 'href="r?v=HS" data-kind="warning">Review 1 suspected hybrid<' in action_of(no_error)
    only_fixes = [r for r in ROWS if r["kind"] in ("fix", "ok", "neutral")]
    assert 'href="r?v=VC" data-kind="fix">Review 10 corrections<' in action_of(only_fixes)
    # a zero count never wins
    zeroed = [dict(r, count=0) if r["kind"] == "error" else r for r in ROWS]
    assert 'data-kind="warning"' in action_of(zeroed)


def test_a_clean_run_takes_the_fallback_or_shows_no_action() -> None:
    clean = [r for r in ROWS if r["kind"] in ("ok", "neutral")]
    assert action_of(clean) == ""
    html = action_of(clean, fallback={"text": "Download the report", "href": "report.html"})
    assert html == (
        '<p class="primary-action"><a class="button primary" href="report.html">Download the report</a></p>'
    )


# ----------------------------------------------------------------------------- navigation
def test_breadcrumbs_mark_the_current_page() -> None:
    items = [{"title": "Projects", "href": "/"}, {"title": "Run 1", "href": "/runs/1"}]
    html = render("{{ ui.breadcrumbs(items) }}", items=items)
    well_formed(html)
    assert '<nav class="breadcrumbs" aria-label="Breadcrumb">' in html
    assert '<li><a href="/">Projects</a></li>' in html
    assert '<li><a href="/runs/1" aria-current="page">Run 1</a></li>' in html
    assert render("{{ ui.breadcrumbs([]) }}").strip() == ""


def test_tabs_mark_the_current_section_and_show_counts() -> None:
    items = [
        {"title": "Overview", "href": "/r", "current": True, "count": None},
        {"title": "References", "href": "/r/references", "current": False, "count": 40},
    ]
    html = render('{{ ui.tabs(items, "Run sections") }}', items=items)
    well_formed(html)
    assert '<nav class="toc run-nav" aria-label="Run sections">' in html
    assert '<li><a href="/r" aria-current="page">Overview</a></li>' in html
    # the count is inside the link: the current-tab underline and the focus ring cover it
    assert '<li><a href="/r/references">References<span class="count">40</span></a></li>' in html


def test_data_table_shell() -> None:
    source = (
        '{% call ui.data_table("Verdicts", [("Verdict", ""), ("Publications", "num")], table_id="v") %}'
        '<tr><th scope="row">Verified</th><td class="num">3</td></tr>{% endcall %}'
    )
    html = render(source)
    well_formed(html)
    assert '<table class="data" id="v">' in html and "<caption>Verdicts</caption>" in html
    assert '<th scope="col" class="num">Publications</th>' in html


def test_button_link() -> None:
    assert render('{{ ui.button_link("Open", "/x") }}') == '<a class="button" href="/x">Open</a>'
    assert render('{{ ui.button_link("Start", "/s", primary=true) }}') == (
        '<a class="button primary" href="/s">Start</a>'
    )
