"""The run overview in figures and words: the numbers board adds up to the publications, the
sentence says the same figures, the one primary action follows the worst finding, findings with
nothing found are folded into one "None:" line, and state chips have the right classes."""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator
from functools import cache

import pytest

from citeproof.model.enums import Verdict
from citeproof.model.manifest import Report
from citeproof.report.html_report import (
    ERROR_FINDING_RULE,
    NOT_VERIFIED_CODE,
    VERDICT_ORDER,
    BoardRow,
    FindingRow,
    board_rows,
    build_view,
    fold_findings,
    headline,
    primary_action,
)
from citeproof.web.overview import build_overview, references_href
from tests.e2e.api_core.helpers import ApiWorld
from tests.e2e.web_core.helpers import BIB_BYTES, page, run_id_of, start_check, web_world
from tests.unit.report_html.sample import sample_report

CODES: tuple[str, ...] = (*(v.value for v in VERDICT_ORDER), NOT_VERIFIED_CODE)


def row(code: str, count: int) -> BoardRow:
    kinds = {
        "LIKELY_FABRICATED": "error",
        "ID_POINTS_ELSEWHERE": "error",
        "IDENTIFIER_CONFLICT": "warning",
        "HYBRID_SUSPECTED": "warning",
        "AMBIGUOUS": "warning",
        "METADATA_MISMATCH": "warning",
        "VERIFIED_WITH_CORRECTIONS": "fix",
        "VERIFIED": "ok",
    }
    kind = kinds.get(code, "neutral")
    action = f"Review {code}" if kind in ("error", "warning", "fix") else None
    return BoardRow(kind, code, code.title(), count, f"r?verdict={code}", action=action)


# ----------------------------------------------------------------------------- the sentence
def test_the_sentence_of_a_typical_run() -> None:
    rows = [
        row("LIKELY_FABRICATED", 2),
        row("HYBRID_SUSPECTED", 1),
        row("METADATA_MISMATCH", 2),
        row("VERIFIED_WITH_CORRECTIONS", 10),
        row("VERIFIED", 18),
        row("UNVERIFIED", 7),
    ]
    hl = headline(rows, 40)
    assert hl.key == "2 references look fabricated."
    assert hl.tone == "error"
    assert hl.rest == (
        "3 more need a closer look, and 10 can be corrected from registry evidence. "
        "18 are verified; 7 could not be confirmed in the reachable registries, "
        "which is not evidence of fabrication."
    )
    assert sum(n for _, n in hl.parts) == 40


@pytest.mark.parametrize(
    ("rows", "key", "tone"),
    [
        (
            [row("ID_POINTS_ELSEWHERE", 1)],
            "1 reference has an identifier that points to a different work.",
            "warning",  # red marks only a likely fabricated reference
        ),
        (
            [row("LIKELY_FABRICATED", 1), row("ID_POINTS_ELSEWHERE", 2)],
            "1 reference looks fabricated and 2 have an identifier that points to a different work.",
            "error",
        ),
        ([row("AMBIGUOUS", 1), row("VERIFIED", 4)], "1 reference needs a closer look.", ""),
        ([row("VERIFIED", 3)], "No reference looks fabricated or needs a closer look.", "calm"),
        ([row(NOT_VERIFIED_CODE, 4)], "4 references were not verified by this command.", ""),
        (
            [row("UNVERIFIED", 1), row("NOT_CHECKED", 2)],
            "1 reference could not be confirmed in the reachable registries, "
            "which is not evidence of fabrication.",
            "",
        ),
    ],
)
def test_the_key_sentence_names_the_worst_finding(rows: list[BoardRow], key: str, tone: str) -> None:
    hl = headline(rows, sum(r.count for r in rows))
    assert (hl.key, hl.tone) == (key, tone)


def test_an_empty_run_has_a_plain_sentence() -> None:
    hl = headline([], 0)
    assert hl.key == "This run has no references." and hl.parts == ()


def _figures(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"\b(\d+)\b", text)]


@pytest.mark.parametrize("size", [1, 2, 3])
def test_the_sentence_partitions_the_total_for_every_combination(size: int) -> None:
    """Every combination of verdicts: the figures named add up to the total, each exactly once."""
    for combo in itertools.combinations(CODES, size):
        rows = [row(code, i + 1) for i, code in enumerate(combo)]
        total = sum(r.count for r in rows)
        hl = headline(rows, total)
        assert sum(n for _, n in hl.parts) == total, combo
        assert hl.key and hl.key.endswith("."), combo
        text = f"{hl.key} {hl.rest}"
        # verdict groups that share a sentence clause (closer look, not verified) are summed
        assert sum(_figures(text)) == total, (combo, text)


# ----------------------------------------------------------------------------- the board
def test_board_rows_add_up_to_the_publications_and_follow_the_verdict_order() -> None:
    view = build_view(sample_report())
    rows = board_rows(view.publications, lambda code: references_href("/runs/x", code))
    assert sum(r.count for r in rows) == len(view.publications)
    assert all(r.count > 0 for r in rows)
    assert [r.code for r in rows] == sorted((r.code for r in rows), key=CODES.index)
    assert all(r.href == f"/runs/x/references?verdict={r.code}" for r in rows)
    kinds = {r.code: r.kind for r in rows}
    assert kinds["VERIFIED_WITH_CORRECTIONS"] == "fix" and kinds["VERIFIED"] == "ok"
    assert kinds[NOT_VERIFIED_CODE] == "neutral"
    fix = next(r for r in rows if r.code == "VERIFIED_WITH_CORRECTIONS")
    assert fix.note == "2 proposed field changes"


def test_build_overview_of_the_sample() -> None:
    view = build_view(sample_report())
    overview = build_overview(view, "/runs/x")
    assert overview.total == len(view.publications) == 5
    assert overview.title == "5 publications"
    assert sum(n for _, n in overview.headline.parts) == overview.total
    # no verdict asks for a look, but there is an issue of error severity: the sentence is not
    # the calm one and the action names it
    assert overview.headline.tone == "error"  # red, like the Error chips
    assert overview.headline.key == "1 issue of error severity needs attention."
    assert overview.action is not None
    assert overview.action.href == "/runs/x/issues?severity=error"
    assert overview.action.action == "Review 1 issue of error severity"


@cache
def _verify_bib_report() -> Report:
    from tests.golden.verify_bib.scenario import run_replay

    return run_replay().report


@pytest.mark.parametrize("which", ["sample", "verify_bib"])
def test_the_web_overview_and_the_report_say_the_same(which: str) -> None:
    """One implementation: for the same run the web overview and the static report show the
    same board figures, the same sentence and the same action text; only the links differ."""
    report = sample_report() if which == "sample" else _verify_bib_report()
    view = build_view(report)
    overview = build_overview(view, "/runs/x")
    assert overview.headline == view.headline
    assert [(r.code, r.count, r.label, r.note, r.action) for r in overview.rows] == [
        (r.code, r.count, r.label, r.note, r.action) for r in view.board
    ]
    assert overview.action is not None and view.primary is not None
    assert overview.action.action == view.primary.action
    assert overview.action.href.startswith("/runs/x/") and view.primary.href.startswith("#")


def test_the_retraction_action_links_to_its_issues() -> None:
    """With no error verdict, a retracted work is the worst finding: the action names it and
    opens the Issues page filtered by the retraction rule."""
    view = build_view(_verify_bib_report())
    rows = tuple(r for r in board_rows(view.publications, lambda c: c) if r.kind != "error")
    action = primary_action(
        rows, 1, "/i?severity=error", view.key_findings, lambda code: f"/i?rule={ERROR_FINDING_RULE[code]}"
    )
    assert action is not None
    assert (action.action, action.href) == ("Review 2 retracted references", "/i?rule=CP-STAT-001")


# ----------------------------------------------------------------------------- the primary action
def test_the_primary_action_follows_the_worst_finding() -> None:
    rows = [
        row("LIKELY_FABRICATED", 2),
        row("HYBRID_SUSPECTED", 1),
        row("VERIFIED_WITH_CORRECTIONS", 10),
        row("VERIFIED", 18),
    ]
    assert primary_action(rows, 5, "i") == rows[0]
    assert primary_action(rows[1:], 5, "i") == rows[1]
    errors = primary_action(rows[2:], 5, "/i?severity=error")
    assert errors is not None and errors.kind == "error"
    assert (errors.action, errors.href) == ("Review 5 issues of error severity", "/i?severity=error")
    assert primary_action(rows[2:], 0, "i") == rows[2]
    assert primary_action(rows[3:], 0, "i") is None


def test_the_action_texts_name_the_figure() -> None:
    view = build_view(sample_report())
    rows = board_rows(view.publications, lambda code: references_href("/r", code))
    fix = next(r for r in rows if r.kind == "fix")
    assert fix.action == "Review the corrections of 1 reference"
    assert all(r.action is None for r in rows if r.kind in ("ok", "neutral"))


# ----------------------------------------------------------------------------- findings
def finding(code: str, count: int, stage: str = "verdict", suppressed: int = 0) -> FindingRow:
    return FindingRow(code, code, "warning", count, "publications", "", (), stage, suppressed)


def test_zero_count_findings_fold_into_the_none_labels() -> None:
    rows = [
        finding("likely_fabricated", 2),
        finding("retracted", 0),
        finding("uncited", 0, stage="citations"),
        finding("duplicates", 0, stage="duplicates", suppressed=3),
        finding("ambiguous", 0),
    ]
    fold = fold_findings(rows, ("verdict", "duplicates"))
    assert [f.code for f in fold.shown] == ["likely_fabricated"]
    assert fold.none_labels == ("retracted or withdrawn works", "ambiguous matches")
    assert fold.held_text == "Only suppressed findings: duplicate entries (3)."
    assert fold.unchecked_text == "Not checked by this command: uncited entries."
    assert fold.folded.split() == ["retracted", "uncited", "duplicates", "ambiguous"]


# ----------------------------------------------------------------------------- the page
@pytest.fixture(scope="module")
def finished(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[ApiWorld, str]]:
    base = tmp_path_factory.mktemp("web-overview")
    with web_world(base) as world:
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)]))
        world.services.worker.wait(rid, timeout_s=600)
        yield world, rid


def test_the_board_on_the_page_adds_up_and_matches_the_report(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    text, checker = page(world.client, f"/runs/{rid}")
    view = build_view(world.services.runs.report(rid))
    total = int(re.search(r'class="tally-col"[^>]*data-total="(\d+)"', text).group(1))  # type: ignore[union-attr]
    counts = [int(n) for n in re.findall(r'class="tally-row is-[a-z]+" data-count="(\d+)"', text)]
    assert total == len(view.publications) == sum(counts)
    assert f'<h2 id="board-title" class="tally-title">{total} publications</h2>' in text
    for verdict in {p.verdict for p in view.publications if p.verdict is not None}:
        n = sum(1 for p in view.publications if p.verdict is verdict)
        assert f'href="/runs/{rid}/references?verdict={verdict.value}"><span class="tally-n">{n}<' in text
    # the sentence names the same figures (and, apart, the error findings outside the board)
    sentence = re.search(r'<h2 id="summary-title" class="headline">(.*?)</h2>', text, flags=re.S)
    assert sentence is not None
    rest = re.search(r'<p class="headline-rest">(.*?)</p>', text, flags=re.S)
    words = re.sub(r"<[^>]+>", "", sentence.group(1) + " " + (rest.group(1) if rest else ""))
    hl = build_overview(view, f"/runs/{rid}").headline
    assert sum(n for _, n in hl.parts) == total
    assert sum(_figures(words)) == total + sum(n for _, n in hl.alerts)
    fabricated = sum(1 for p in view.publications if p.verdict is Verdict.LIKELY_FABRICATED)
    assert f'<span class="headline-key">{fabricated} references look fabricated' in text
    # the strip repeats the board and is hidden from screen readers
    assert re.search(r'<svg class="strip" viewBox="0 0 ' + str(total) + r' 12"[^>]*aria-hidden="true"', text)
    assert checker.headings.count(1) == 1


def test_one_primary_action_chosen_by_the_worst_finding(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    text, _ = page(world.client, f"/runs/{rid}")
    view = build_view(world.services.runs.report(rid))
    fabricated = sum(1 for p in view.publications if p.verdict is Verdict.LIKELY_FABRICATED)
    actions = re.findall(r'<a class="button primary" href="([^"]+)"[^>]*>([^<]+)</a>', text)
    assert actions == [
        (
            f"/runs/{rid}/references?verdict=LIKELY_FABRICATED",
            f"Review {fabricated} likely fabricated references",
        )
    ]
    # source order: the sentence, the counts line, the action, then the board and the findings
    assert text.index('id="summary-title"') < text.index('class="lead"') < text.index("primary-action")
    assert text.index("primary-action") < text.index('class="tally-col"') < text.index('id="key-findings"')


def test_zero_count_findings_are_one_none_line_on_the_page(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    text, _ = page(world.client, f"/runs/{rid}")
    lines = re.findall(r'<tr class="findings-none"[^>]*>\s*<td colspan="3">(.*?)</td>', text, flags=re.S)
    assert lines
    for line in lines:
        assert line.count("<strong>None:</strong>") <= 1
    assert any('<span class="none-line"><strong>None:</strong>' in line for line in lines)


def test_state_chips_on_the_overview(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    text, _ = page(world.client, f"/runs/{rid}")
    # only error states use the solid chip; warnings are tints, corrections a tinted outline
    # each chip carries its verdict code (data-verdict) or finding (data-state) for the stylesheet
    for tone, label in (
        ("error", "Likely fabricated"),
        ("warning", "Hybrid suspected"),
        ("warning", "Metadata mismatch"),
        ("corrected", "Verified with corrections"),
        ("verified", "Verified"),
        ("neutral", "Unverified"),
    ):
        assert re.search(
            rf'<span class="badge tone-{tone}"(?: data-(?:verdict|state)="[A-Za-z_]+")?>{label}</span>', text
        ), label
    assert '<span class="badge tone-error" data-verdict="LIKELY_FABRICATED">Likely fabricated</span>' in text
    assert re.search(r'<th scope="col" class="num"><span class="badge tone-info" data-severity="info">', text)
    # board rows: one kind per state, error rows first
    kinds = re.findall(r'class="tally-row is-([a-z]+)"', text)
    order = ["error", "warning", "fix", "ok", "neutral"]
    assert kinds == sorted(kinds, key=order.index)


def test_run_pages_load_nothing_from_elsewhere(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    for path in (
        f"/runs/{rid}",
        f"/runs/{rid}/references",
        f"/runs/{rid}/issues",
        f"/runs/{rid}/corrections",
    ):
        _text, checker = page(world.client, path)
        for tag, attrs in checker.tags:
            if tag in ("link", "script", "img", "iframe", "source"):
                url = str(attrs.get("href") or attrs.get("src") or "")
                assert url.startswith("/static/"), (path, tag, url)
            if tag == "form":
                assert str(attrs.get("action", "/")).startswith("/"), (path, attrs)


def test_words_first_on_a_phone_and_no_motion(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    text, checker = page(world.client, f"/runs/{rid}")
    css = world.client.get("/static/css/citeproof.css").text
    # the sentence comes before the board in the source, so reading and focus order match
    # what a phone shows; no CSS reordering is used
    assert '<section class="section summary" aria-labelledby="summary-title">' in text
    assert text.index('id="summary-title"') < text.index('id="board-title"')
    assert "order: -1" not in css
    # nothing moves unless the reader allows it, and nothing on the page is styled inline
    reduced = re.search(r"@media \(prefers-reduced-motion: reduce\) \{(.*?)\n\}", css, flags=re.S)
    assert reduced is not None and "animation: none" in reduced.group(1)
    assert all("style" not in attrs for _tag, attrs in checker.tags)
