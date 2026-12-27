"""The report summary: the numbers board, the sentence beside it, the one primary action, the
folded "None:" line of the findings, the state chips, the print rules and the self-contained file.
"""

from __future__ import annotations

import base64
import hashlib
import html as html_lib
import re
from collections.abc import Sequence
from functools import cache

import pytest

from citeproof.adapters.templates import load_stylesheet, template_environment
from citeproof.branding import TAGLINE_LINKS
from citeproof.model.enums import Outcome, Verdict
from citeproof.model.manifest import Report
from citeproof.report.html_report import (
    NOT_VERIFIED_CODE,
    VERDICT_MEANING,
    VERDICT_ORDER,
    BoardRow,
    FindingRow,
    board_rows,
    build_view,
    fold_findings,
    headline,
    primary_action,
    report_stylesheet,
)
from tests.unit.report_html.helpers import check_html, render
from tests.unit.report_html.sample import sample_report


@cache
def _verify_bib_report() -> Report:
    from tests.golden.verify_bib.scenario import run_replay

    return run_replay().report


def _row(kind: str, code: str, count: int, action: str | None = None) -> BoardRow:
    return BoardRow(kind=kind, code=code, label=code, count=count, href=f"#{code}", action=action)


def _rows(**counts: int) -> tuple[BoardRow, ...]:
    """Board rows with the given counts per verdict value (or NONE), in board order."""
    view_kind = {
        "LIKELY_FABRICATED": "error",
        "ID_POINTS_ELSEWHERE": "error",
        "IDENTIFIER_CONFLICT": "warning",
        "HYBRID_SUSPECTED": "warning",
        "AMBIGUOUS": "warning",
        "METADATA_MISMATCH": "warning",
        "VERIFIED_WITH_CORRECTIONS": "fix",
        "VERIFIED": "ok",
    }
    order = [v.value for v in VERDICT_ORDER] + [NOT_VERIFIED_CODE]
    return tuple(
        _row(view_kind.get(code, "neutral"), code, counts[code], f"act {code}")
        for code in order
        if counts.get(code)
    )


def _tally(html: str) -> tuple[int, list[int]]:
    total = int(re.search(r'class="tally-col"[^>]*data-total="(\d+)"', html).group(1))  # type: ignore[union-attr]
    counts = [int(n) for n in re.findall(r'<li class="tally-row is-[a-z]+" data-count="(\d+)">', html)]
    return total, counts


# ----------------------------------------------------------------------------- the board
@pytest.mark.parametrize("which", ["sample", "verify_bib"])
def test_board_partitions_the_publications(which: str) -> None:
    report = sample_report() if which == "sample" else _verify_bib_report()
    view = build_view(report)
    assert sum(r.count for r in view.board) == len(view.publications) > 0
    assert all(r.count > 0 for r in view.board)
    html = render(report).decode("utf-8")
    total, counts = _tally(html)
    assert total == len(view.publications) == sum(counts)
    assert f'<h2 id="board-title" class="tally-title">{view.board_title}</h2>' in html
    # the sentence names the same figures, and they add up to the same total
    assert view.headline is not None
    assert sum(n for _, n in view.headline.parts) == total


def test_board_rows_follow_the_verdict_order_and_kinds() -> None:
    view = build_view(_verify_bib_report())
    codes = [r.code for r in view.board]
    order = [v.value for v in VERDICT_ORDER] + [NOT_VERIFIED_CODE]
    assert codes == sorted(codes, key=order.index)
    kinds = {r.code: r.kind for r in view.board}
    assert kinds["LIKELY_FABRICATED"] == "error"
    assert kinds["HYBRID_SUSPECTED"] == "warning"
    assert kinds["VERIFIED_WITH_CORRECTIONS"] == "fix"
    assert kinds["VERIFIED"] == "ok"
    assert kinds["UNVERIFIED"] == "neutral"


def test_board_rows_link_inside_the_file() -> None:
    report = _verify_bib_report()
    html = render(report).decode("utf-8")
    view = build_view(report)
    for row in view.board:
        assert row.href.startswith("#")
        assert f'id="{row.href[1:]}"' in html, row.href
    hrefs = {r.code: r.href for r in view.board}
    assert hrefs["LIKELY_FABRICATED"] == "#finding-likely_fabricated"
    assert hrefs["VERIFIED"] == "#references"
    # this run proposed no corrections, so the row does not lead to an empty section
    assert not report.result.corrections
    assert hrefs["VERIFIED_WITH_CORRECTIONS"] == "#references"


def test_publications_without_a_result_get_a_not_verified_row() -> None:
    view = build_view(sample_report())
    row = next(r for r in view.board if r.code == NOT_VERIFIED_CODE)
    assert (row.label, row.kind) == ("Not verified", "neutral")
    assert row.count == sum(1 for p in view.publications if p.verdict is None)


def test_board_of_no_publications_is_empty() -> None:
    assert board_rows((), lambda code: "#" + code) == ()
    assert headline((), 0).key == "This run has no references."


# ----------------------------------------------------------------------------- the sentence
def test_sentence_leads_with_fabricated_references() -> None:
    h = headline(_rows(LIKELY_FABRICATED=2, HYBRID_SUSPECTED=1, METADATA_MISMATCH=2,
                       VERIFIED_WITH_CORRECTIONS=10, VERIFIED=18, UNVERIFIED=7), 40)  # fmt: skip
    assert (h.key, h.tone) == ("2 references look fabricated.", "error")
    assert h.rest == (
        "3 more need a closer look, and 10 can be corrected from registry evidence. "
        "18 are verified; 7 could not be confirmed in the reachable registries, "
        "which is not evidence of fabrication."
    )
    assert sum(n for _, n in h.parts) == 40


def test_sentence_singular_and_closer_look_lead() -> None:
    h = headline(_rows(AMBIGUOUS=1, VERIFIED=1), 2)
    assert (h.key, h.tone) == ("1 reference needs a closer look.", "")
    assert h.rest == "1 is verified."


def test_sentence_is_calm_when_nothing_is_wrong() -> None:
    h = headline(_rows(VERIFIED=5), 5)
    assert (h.key, h.tone) == ("No reference looks fabricated or needs a closer look.", "calm")
    assert h.rest == "5 are verified."


@pytest.mark.parametrize("count", [1, 3])
def test_unverified_is_never_called_not_found(count: int) -> None:
    """UNVERIFIED also covers works that registries found but whose version is not confirmed
    (``verdict.merged_versions@1``): neither the sentence nor the legend may call them not found."""
    h = headline(_rows(UNVERIFIED=count), count)
    text = f"{h.key} {h.rest}"
    assert "not found" not in text
    assert "could not be confirmed in the reachable registries" in text
    assert "not found" not in VERDICT_MEANING[Verdict.UNVERIFIED].lower()


def test_unverified_reference_found_by_registries_is_not_called_not_found() -> None:
    """With DBLP disabled, the merged-versions reference of the full_check golden ("Attention Is
    All You Need", which DBLP confirms otherwise) is UNVERIFIED although two registries found it;
    the rendered report must not describe it as not found."""
    from tests.golden.full_check.scenario import config, run_replay

    cfg = config()
    providers = dict(cfg.providers)
    providers["dblp"] = providers["dblp"].model_copy(update={"enabled": False})
    outcome = run_replay(cfg=cfg.model_copy(update={"providers": providers}))
    found_unverified = [
        v
        for v in outcome.result.verifications
        if v.verdict is Verdict.UNVERIFIED and any(c.outcome is Outcome.FOUND for c in v.coverage)
    ]
    assert found_unverified, "the golden no longer has an UNVERIFIED reference with found coverage"
    page = html_lib.unescape(re.sub(r"<[^>]+>", " ", outcome.outputs["report.html"].decode("utf-8")))
    page = " ".join(page.split())
    for phrase in ("was not found", "were not found", "Searched, but not found"):
        assert phrase not in page


def test_sentence_when_verification_did_not_run() -> None:
    h = headline(_rows(NONE=3), 3)
    assert h.key == "3 references were not verified by this command."
    assert (h.tone, h.rest, h.parts) == ("", "", (("not_verified", 3),))


@pytest.mark.parametrize(
    "counts",
    [
        {"LIKELY_FABRICATED": 1},
        {"ID_POINTS_ELSEWHERE": 2, "UNRESOLVED": 1, "NOT_CHECKED": 1},
        {"LIKELY_FABRICATED": 1, "ID_POINTS_ELSEWHERE": 1, "IDENTIFIER_CONFLICT": 3, "NONE": 4},
        {"UNVERIFIED": 3, "NOT_CHECKED": 2},
        {"VERIFIED_WITH_CORRECTIONS": 4},
    ],
)
def test_sentence_figures_add_up_to_the_total(counts: dict[str, int]) -> None:
    rows = _rows(**counts)
    total = sum(counts.values())
    h = headline(rows, total)
    assert sum(n for _, n in h.parts) == total
    figures = [int(n) for n in re.findall(r"\b(\d+)\b", f"{h.key} {h.rest}")]
    assert sum(figures) == total


# ----------------------------------------------------------------------------- primary action
def test_primary_action_takes_the_worst_finding() -> None:
    rows = _rows(HYBRID_SUSPECTED=1, LIKELY_FABRICATED=2, VERIFIED_WITH_CORRECTIONS=3)
    assert primary_action(rows, 5, "#issues") == rows[0]
    assert primary_action(rows, 5, "#issues").code == "LIKELY_FABRICATED"  # type: ignore[union-attr]
    warning_only = _rows(METADATA_MISMATCH=1, VERIFIED_WITH_CORRECTIONS=3)
    assert primary_action(warning_only, 5, "#issues").code == "METADATA_MISMATCH"  # type: ignore[union-attr]


def test_primary_action_falls_back_to_errors_then_corrections() -> None:
    rows = _rows(VERIFIED_WITH_CORRECTIONS=3, VERIFIED=2)
    errors = primary_action(rows, 2, "#issues")
    assert errors is not None
    assert (errors.action, errors.href) == ("Review 2 issues of error severity", "#issues")
    fix = primary_action(rows, 0, "#issues")
    assert fix is not None and fix.code == "VERIFIED_WITH_CORRECTIONS"
    assert primary_action(_rows(VERIFIED=2), 0, "#issues") is None


def test_report_shows_one_primary_action() -> None:
    html = render(_verify_bib_report()).decode("utf-8")
    actions = re.findall(r'<a class="button primary" href="([^"]+)" data-kind="(\w+)">([^<]+)</a>', html)
    assert actions == [("#finding-likely_fabricated", "error", "Review 3 likely fabricated references")]
    sample = render(sample_report()).decode("utf-8")
    assert sample.count('class="button primary"') == 1
    assert 'href="#issues" data-kind="error">Review 1 issue of error severity</a>' in sample


def _error_finding(code: str, count: int) -> FindingRow:
    return FindingRow(code, code.title(), "error", count, "publication", "", (), "verdict")


def _key_findings(**counts: int) -> tuple[FindingRow, ...]:
    codes = ("likely_fabricated", "id_points_elsewhere", "retracted", "cited_missing")
    return tuple(_error_finding(code, counts.get(code, 0)) for code in codes)


def test_a_run_whose_only_problem_is_a_retraction() -> None:
    """Everything verified, one cited work retracted: the sentence is not the calm one, it
    names the retraction, and the action names it too and links to its findings row."""
    rows = _rows(VERIFIED_WITH_CORRECTIONS=1, VERIFIED=3)
    findings = _key_findings(retracted=1)
    h = headline(rows, 4, findings, errors=1)
    assert (h.key, h.tone) == ("1 cited work has been retracted or withdrawn.", "warning")
    assert h.rest == "1 can be corrected from registry evidence. 3 are verified."
    assert sum(n for _, n in h.parts) == 4 and h.alerts == (("retracted", 1),)
    action = primary_action(rows, 1, "#issues", findings, lambda code: f"#finding-{code}")
    assert action is not None
    assert (action.kind, action.action, action.href) == (
        "error",
        "Review 1 retracted reference",
        "#finding-retracted",
    )


def test_error_findings_are_said_after_an_error_verdict() -> None:
    rows = _rows(LIKELY_FABRICATED=2, AMBIGUOUS=1, VERIFIED=5)
    findings = _key_findings(retracted=2, cited_missing=1)
    h = headline(rows, 8, findings, errors=4)
    # the heading stays the one key clause; the error findings get their own sentence
    assert (h.key, h.tone) == ("2 references look fabricated.", "error")
    assert h.rest == (
        "1 more needs a closer look. 2 cited works have been retracted or withdrawn and 1 cited key "
        "is missing from the bibliography. 5 are verified."
    )
    figures = [int(n) for n in re.findall(r"\b(\d+)\b", f"{h.key} {h.rest}")]
    assert sum(n for _, n in h.parts) == 8
    assert sum(figures) == 8 + sum(n for _, n in h.alerts)
    assert h.alerts == (("retracted", 2), ("cited_missing", 1))
    both = headline(_rows(VERIFIED=5), 5, findings)
    assert both.key == (
        "2 cited works have been retracted or withdrawn and 1 cited key is missing from the bibliography."
    )
    # a fabricated reference still comes first; then the retraction, then the missing key
    assert primary_action(rows, 4, "#issues", findings, lambda c: "#" + c) == rows[0]
    no_fabricated = _rows(METADATA_MISMATCH=1, VERIFIED=5)
    first = primary_action(no_fabricated, 4, "#issues", findings, lambda c: "#" + c)
    assert first is not None and first.action == "Review 2 retracted references"
    missing = primary_action(no_fabricated, 4, "#issues", _key_findings(cited_missing=3), lambda c: "#" + c)
    assert missing is not None
    assert (missing.action, missing.href) == (
        "Review 3 cited keys missing from the bibliography",
        "#cited_missing",
    )


def test_calm_only_without_error_findings_or_errors() -> None:
    rows = _rows(VERIFIED=5)
    assert headline(rows, 5).tone == "calm"
    assert headline(rows, 5, _key_findings(), errors=0).tone == "calm"
    errors = headline(rows, 5, _key_findings(), errors=2)
    assert (errors.key, errors.tone) == ("2 issues of error severity need attention.", "error")
    assert errors.alerts == (("errors", 2),)
    # a closer look still leads before generic errors, and is never calm
    closer = headline(_rows(AMBIGUOUS=1, VERIFIED=4), 5, _key_findings(), errors=2)
    assert (closer.key, closer.tone) == ("1 reference needs a closer look.", "")


def test_the_headline_is_red_only_for_a_fabricated_reference() -> None:
    """Red (tone ``error``) marks only a reference that looks fabricated; an identifier that
    points elsewhere leads in amber (``warning``)."""
    elsewhere = headline(_rows(ID_POINTS_ELSEWHERE=1, VERIFIED=5), 6)
    assert elsewhere.tone == "warning"
    assert elsewhere.key == "1 reference has an identifier that points to a different work."
    both = headline(_rows(LIKELY_FABRICATED=1, ID_POINTS_ELSEWHERE=1, VERIFIED=5), 7)
    assert both.tone == "error"


def test_report_names_the_retraction_in_the_summary() -> None:
    """The verify_bib replay cites retracted works: the report's sentence names them."""
    view = build_view(_verify_bib_report())
    retracted = next(f for f in view.key_findings if f.code == "retracted")
    assert view.headline is not None and retracted.count == 2
    assert view.headline.key == (
        "3 references look fabricated and 2 have an identifier that points to a different work."
    )
    assert "2 cited works have been retracted or withdrawn." in view.headline.rest
    assert view.headline.tone == "error"
    assert ("retracted", 2) in view.headline.alerts
    assert sum(n for _, n in view.headline.parts) == len(view.publications)


# ----------------------------------------------------------------------------- None: line
def _finding(code: str, count: int, stage: str = "verdict", suppressed: int = 0) -> FindingRow:
    return FindingRow(code, code, "error", count, "publication", "", (), stage, suppressed)


def test_findings_with_nothing_found_fold_into_one_none_line() -> None:
    rows: Sequence[FindingRow] = (
        _finding("likely_fabricated", 0),
        _finding("retracted", 2),
        _finding("cited_missing", 0, "rules", suppressed=1),
        _finding("uncited", 0, "rules"),
        _finding("duplicates", 0, "duplicates"),
    )
    fold = fold_findings(rows, ("verdict", "rules"))
    assert [f.code for f in fold.shown] == ["retracted"]
    assert fold.none_labels == ("likely fabricated references", "uncited entries")
    assert fold.held_text == "Only suppressed findings: cited keys missing from the bibliography (1)."
    assert fold.unchecked_text == "Not checked by this command: duplicate entries."
    assert fold.folded == "likely_fabricated cited_missing uncited duplicates"


def test_report_none_line_is_one_grey_line_per_table() -> None:
    html = render(sample_report()).decode("utf-8")
    key = html[html.index('id="key-findings"') : html.index('id="other-findings"')]
    assert key.count("<strong>None:</strong>") == 1
    assert (
        "<strong>None:</strong> likely fabricated references, identifiers that point elsewhere, "
        "retracted or withdrawn works, cited keys missing from the bibliography and uncited entries."
    ) in key
    assert "data-finding=" not in key


# ----------------------------------------------------------------------------- state chips
def test_chip_classes_per_state() -> None:
    html = render(_verify_bib_report()).decode("utf-8")
    summary = html[html.index('id="summary"') : html.index('id="references"')]
    assert '<span class="badge tone-error" data-state="likely_fabricated">Likely fabricated</span>' in summary
    for code, label in (
        ("hybrid_suspected", "Hybrid suspected"),
        ("metadata_mismatch", "Metadata mismatch"),
        ("identifier_conflict", "Identifier conflict"),
    ):
        assert f'<span class="badge tone-warning" data-state="{code}">{label}</span>' in summary
    assert (
        '<span class="badge tone-verified" data-verdict="VERIFIED_WITH_CORRECTIONS">'
        "Verified with corrections</span>"
    ) in summary
    assert '<span class="badge tone-info" data-severity="info">Info</span>' in summary
    assert '<span class="badge tone-neutral" data-verdict="UNVERIFIED">Unverified</span>' in summary


def test_only_error_chips_are_solid() -> None:
    css = load_stylesheet()

    def block(selector: str) -> str:
        match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
        assert match is not None, selector
        return match.group(1)

    assert "var(--error)" in block(".tone-error").split("background-color:")[1].split(";")[0]
    assert "var(--warning-tint)" in block(".tone-warning")
    assert "var(--paper)" in block(".tone-info") and "var(--info)" in block(".tone-info")
    assert "var(--paper)" in block(".tone-verified")
    assert "var(--verified-tint)" in block('.badge[data-verdict="VERIFIED_WITH_CORRECTIONS"]')
    assert "#0057ff" not in block(".tone-info").lower()


# ----------------------------------------------------------------------------- the file itself
def _style_and_csp(html: str) -> tuple[str, str]:
    style = re.search(r"<style>(.*?)</style>", html, re.S)
    csp = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', html)
    assert style is not None and csp is not None
    return style.group(1), html_lib.unescape(csp.group(1))


def test_print_rules_are_embedded_and_covered_by_the_policy() -> None:
    html = render(sample_report()).decode("utf-8")
    style, csp = _style_and_csp(html)
    assert style == report_stylesheet(load_stylesheet(), template_environment())
    assert style.startswith(load_stylesheet().rstrip("\n"))
    digest = base64.b64encode(hashlib.sha256(style.encode("utf-8")).digest()).decode("ascii")
    assert f"style-src 'sha256-{digest}'" in csp
    printed = style[
        style.index("/* ---------------------------------------------------------------- print (report)") :
    ]
    assert "@media print" in printed
    assert re.search(r"\.site-header \{[^}]*background-color: var\(--paper\);", printed)
    assert re.search(r"main > \.section \{\s*break-before: page;", printed)
    assert re.search(r"tr,\s*\.panel,\s*\.tally-row,\s*dl\.facts \{\s*break-inside: avoid;", printed)
    # no colour literals: the print rules use the tokens of citeproof.css
    assert re.search(r"#[0-9a-fA-F]{3,8}\b", printed) is None


def test_report_makes_no_external_requests_and_needs_no_script() -> None:
    for report in (sample_report(), _verify_bib_report()):
        html = render(report).decode("utf-8")
        assert check_html(html.encode("utf-8")).errors == []
        assert "<script" not in html
        assert re.findall(r'\s(?:src|srcset|poster|data)="', html) == []
        # the only links out are the names of the footer's closing line (followed, never loaded)
        outside = [h for h in re.findall(r'\shref="([^"]*)"', html) if not h.startswith("#")]
        assert outside == [link.url for link in TAGLINE_LINKS]
        style, csp = _style_and_csp(html)
        assert "url(" not in style and "@import" not in style and "@font-face" not in style
        assert "default-src 'none'" in csp and "font-src 'none'" in csp and "script-src 'none'" in csp


def test_no_motion_and_reduced_motion_is_respected() -> None:
    style, _ = _style_and_csp(render(sample_report()).decode("utf-8"))
    assert "@media (prefers-reduced-motion: reduce)" in style
    for prop in ("transition", "animation"):
        for value in re.findall(prop + r"\s*:\s*([^;]+);", style):
            assert value.strip().startswith("none"), (prop, value)
    assert "@keyframes" not in style


# ----------------------------------------------------------------------------- summary markup
@pytest.mark.parametrize("which", ["sample", "verify_bib"])
def test_summary_heading_is_the_key_clause_and_the_order_matches_the_web(which: str) -> None:
    """The h2 (which also names the summary section) holds only the key clause; the rest of the
    sentence is a paragraph. The sentence comes before the board in the source, and the counts
    line before the one action, as on the web overview."""
    report = sample_report() if which == "sample" else _verify_bib_report()
    html = render(report).decode("utf-8")
    heading = re.search(r'<h2 id="summary-title" class="headline">(.*?)</h2>', html, flags=re.S)
    assert heading is not None and "headline-rest" not in heading.group(1)
    assert heading.group(1).count("<span") == 1
    assert re.search(r'</h2>\n<p class="headline-rest">', html)
    order = [
        html.index('id="summary-title"'),
        html.index('<p class="lead">'),
        html.index('class="primary-action"'),
        html.index('id="board-title"'),
        html.index('id="key-findings"'),
    ]
    assert order == sorted(order)


def test_references_without_a_doi_in_a_doi_only_list_are_named_apart() -> None:
    """A reference of a list checked by DOI only that has no DOI was readable: the sentence
    says it has no DOI, never that it could not be read."""
    rows = _rows(VERIFIED=1, NOT_CHECKED=3)
    hl = headline(rows, 4, unreadable=3, no_doi=2)
    assert "2 have no DOI, so they were not looked up" in hl.rest
    assert "1 could not be read, so it was not looked up" in hl.rest
    assert sum(n for _, n in hl.parts) == 4
    only_doi = headline(_rows(VERIFIED=1, NOT_CHECKED=2), 3, unreadable=2, no_doi=2)
    assert "could not be read" not in only_doi.rest
    assert "2 have no DOI, so they were not looked up" in only_doi.rest
