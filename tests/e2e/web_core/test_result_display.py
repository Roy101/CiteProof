"""Display of the result pages: the corrected .bib as the main download, finding messages
shown clean (the exports keep them as they are), "What to do" with title searches on a reference
that was not found or whose identifier points elsewhere, and the solid Error chip."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from urllib.parse import quote

import pytest

from citeproof.model.enums import Verdict
from citeproof.web.filters import message_text
from citeproof.web.views import title_searches
from tests.e2e.api_core.helpers import ApiWorld
from tests.e2e.web_core.helpers import BIB_BYTES, page, start_check, web_world

API = "/api/v1"


def _started_run(world: ApiWorld, location: str) -> str:
    """The run id behind the redirect of a check form: its progress page, or, on a busy
    machine where the run took longer than the form waits, its queue page until it starts."""
    for _ in range(600):
        match = re.fullmatch(r"/runs/([^/]+)/progress", location)
        if match is not None:
            return match.group(1)
        assert location.startswith("/queue/"), location
        answer = world.client.get(location, follow_redirects=False)
        if answer.status_code == 303:
            location = answer.headers["location"]
            continue
        time.sleep(0.5)
    raise AssertionError("the check did not start")


@pytest.fixture(scope="module")
def finished(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[ApiWorld, str]]:
    base = tmp_path_factory.mktemp("web-result-display")
    with web_world(base) as world:
        response = start_check(world.client, [("refs.bib", BIB_BYTES)])
        assert response.status_code == 303, response.text
        rid = _started_run(world, response.headers["location"])
        world.services.worker.wait(rid, timeout_s=600)
        assert world.services.runs.status(rid).status == "finished"
        yield world, rid


# ----------------------------------------------------------------------------- the filter
@pytest.mark.parametrize(
    ("message", "shown"),
    [
        (
            "DOI '{10.1016/j.cell.2020.99.999}' of 'fabricated2020doi' is not registered with any DOI registration agency.",
            "DOI '10.1016/j.cell.2020.99.999' of 'fabricated2020doi' is not registered with any DOI registration agency.",
        ),
        (
            "'6.' could not be found and independent signals indicate it does not exist (LIKELY_FABRICATED).",
            "Reference 6 could not be found and independent signals indicate it does not exist.",
        ),
        (
            "'1.' shares an identifier with 2. but their titles and authors differ; one identifier is probably wrong.",
            "Reference 1 shares an identifier with reference 2 but their titles and authors differ; one identifier is probably wrong.",
        ),
        (
            "Reference '7.' could not be read reliably, so it was not checked; check its text and punctuation.",
            "Reference 7 could not be read reliably, so it was not checked; check its text and punctuation.",
        ),
        (
            "pages of '4.' are '512\u2013533'; crossref has '512-530'.",
            "pages of reference 4 are '512\u2013533'; crossref has '512-530'.",
        ),
    ],
)
def test_message_text_cleans_the_display(message: str, shown: str) -> None:
    assert message_text(message) == shown


@pytest.mark.parametrize(
    "message",
    [
        "Venue written as CVPR (IEEE) in the entry.",
        "Title {DNA} keeps its braces.",
        "Key 'smith2020' has no year.",
        "",
    ],
)
def test_message_text_leaves_other_text_alone(message: str) -> None:
    assert message_text(message) == message


def test_title_searches_only_for_the_two_verdicts() -> None:
    class Rec:
        def field_value(self, name: str) -> str | None:
            return "Deep {Residual} Learning & more" if name == "title" else None

    links = title_searches(Rec(), Verdict.LIKELY_FABRICATED)
    q = quote("Deep Residual Learning & more", safe="")
    assert links == (
        ("DBLP", f"https://dblp.org/search?q={q}"),
        ("Crossref", f"https://search.crossref.org/search/works?q={q}&from_ui=yes"),
    )
    assert title_searches(Rec(), Verdict.ID_POINTS_ELSEWHERE) == links
    for verdict in (
        *[v for v in Verdict if v not in (Verdict.LIKELY_FABRICATED, Verdict.ID_POINTS_ELSEWHERE)],
        None,
    ):
        assert title_searches(Rec(), verdict) == ()


# ----------------------------------------------------------------------------- the pages
def test_corrected_bib_is_the_one_download_button(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    text, _ = page(world.client, f"/runs/{rid}")
    downloads = text.split('id="downloads-title"', 1)[1].split("</section>", 1)[0]
    buttons = re.findall(r'<a class="button[^"]*" href="([^"]+)"', downloads)
    assert buttons == [f"{API}/runs/{rid}/exports/bib-corrected?decisions=current"]
    assert "Download corrected .bib" in downloads
    # the page keeps its one primary action, the summary's
    assert 'class="button primary"' not in downloads
    # the same download beside the summary, above the tables, as a plain button
    summary = text.split('id="summary-title"', 1)[1].split("</section>", 1)[0]
    assert re.findall(r'<a class="button" href="([^"]+)" data-download="bib-corrected-summary"', summary) == [
        f"{API}/runs/{rid}/exports/bib-corrected?decisions=current"
    ]
    assert text.index('data-download="bib-corrected-summary"') < text.index('id="verdicts-title"')
    assert len(re.findall(r'class="button primary', text.split("<main", 1)[1].split("</main>", 1)[0])) <= 1
    for fmt in ("html", "json", "sarif", "csv"):
        assert f'<li><a href="{API}/runs/{rid}/exports/{fmt}">' in downloads
    # the .bib downloads reflect the decisions stored now, not only those of the run
    for fmt in ("bib-review", "diff"):
        assert f'<li><a href="{API}/runs/{rid}/exports/{fmt}?decisions=current">' in downloads


def test_pages_show_clean_messages_and_exports_keep_them(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    report = world.services.runs.report(rid)
    raw = [
        i.message
        for i in report.result.issues
        if "{10." in i.message or re.search(r" \([A-Z]+_[A-Z_]+\)", i.message)
    ]
    assert raw, "the scenario has a message with a braced DOI or an enum name"
    issues_page, _ = page(world.client, f"/runs/{rid}/issues")
    exported = world.client.get(f"{API}/runs/{rid}/exports/json").text
    for message in raw:
        assert json.dumps(message)[1:-1] in exported
        shown = str(message_text(message)).replace("'", "&#39;")
        assert shown in issues_page
    assert "(LIKELY_FABRICATED)" not in issues_page
    assert not re.search(r"&#39;\{10\.", issues_page)


def _record_page(world: ApiWorld, rid: str, verdict: Verdict) -> str | None:
    report = world.services.runs.report(rid)
    found = next((v for v in report.result.verifications if v.verdict is verdict), None)
    if found is None:
        return None
    text, _ = page(world.client, f"/runs/{rid}/references/{found.record_id}")
    return text


def test_what_to_do_on_a_likely_fabricated_reference(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    text = _record_page(world, rid, Verdict.LIKELY_FABRICATED)
    assert text is not None
    box = text.split("data-what-to-do>", 1)[1].split("</section>", 1)[0]
    assert "What to do" in box and "remove or replace this entry" in box
    assert "Opening a search sends the title to that site." in box
    links = re.findall(
        r'<a href="([^"]+)" rel="noreferrer" target="_blank">Search (DBLP|Crossref) for the title<span class="visually-hidden"> \(opens in a new tab\)</span></a>',
        box,
    )
    assert [site for _href, site in links] == ["DBLP", "Crossref"]
    assert links[0][0].startswith("https://dblp.org/search?q=")
    assert links[1][0].startswith("https://search.crossref.org/search/works?q=")


def test_no_what_to_do_on_a_verified_reference(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    text = _record_page(world, rid, Verdict.VERIFIED)
    assert text is not None
    assert "data-what-to-do" not in text and "dblp.org/search" not in text


def test_error_severity_chip_is_solid_on_the_app_pages(finished: tuple[ApiWorld, str]) -> None:
    world, _rid = finished
    css = world.client.get("/static/css/app.css").text
    rule = css.split('.badge.tone-error[data-severity="error"]:not([data-verdict]) {', 1)[1].split("}", 1)[0]
    assert "background-color: var(--error)" in rule and "color: var(--paper)" in rule
    assert ".toc.run-nav ul {\n    flex-wrap: wrap;" in css
