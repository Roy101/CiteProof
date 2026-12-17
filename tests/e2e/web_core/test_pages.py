"""The core web pages over a finished run: every page renders without JavaScript, carries the
security headers, has CSRF tokens on its forms, and shows what the run found."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from citeproof.api.app import CONTENT_SECURITY_POLICY
from citeproof.model.enums import Verdict
from tests.e2e.api_core.helpers import ApiWorld
from tests.e2e.web_core.helpers import BIB_BYTES, HtmlCheck, page, run_id_of, start_check, web_world


@pytest.fixture(scope="module")
def finished(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[ApiWorld, str]]:
    base = tmp_path_factory.mktemp("web-pages")
    with web_world(base) as world:
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)]))
        world.services.worker.wait(rid, timeout_s=600)
        assert world.services.runs.status(rid).status == "finished"
        yield world, rid


def _forms(checker: HtmlCheck) -> list[dict[str, str | None]]:
    return [attrs for tag, attrs in checker.tags if tag == "form"]


def _record_link(text: str) -> str:
    match = re.search(r'href="(/runs/[^"/]+/references/[0-9a-f]{16}:[0-9]+)"', text)
    assert match is not None
    return match.group(1)


def test_every_core_page_renders_without_javascript(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    pid = world.services.runs.status(rid).project_id
    detail = _record_link(world.client.get(f"/runs/{rid}/references").text)
    for path in ("/", f"/projects/{pid}", f"/runs/{rid}", f"/runs/{rid}/references", detail):
        text, checker = page(world.client, path)
        tags = [t for t, _ in checker.tags]
        # landmarks, a skip link and one h1; content is in the HTML (nothing is built by scripts)
        assert {"header", "nav", "main", "footer"} <= set(tags), path
        assert 'class="skip-link" href="#main"' in text
        assert checker.headings.count(1) == 1, path
        assert 'id="main"' in text
        # scripts are external files only and every script is deferred
        for tag, attrs in checker.tags:
            if tag == "script":
                assert str(attrs.get("src", "")).startswith("/static/js/"), attrs
                assert "defer" in attrs
            assert "style" not in attrs, (path, tag)


def test_security_headers_on_pages_and_static_files(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    for path in ("/", f"/runs/{rid}", "/static/css/app.css", "/static/js/table.js", "/runs/nope"):
        response = world.client.get(path, follow_redirects=False)
        assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY, path
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["x-content-type-options"] == "nosniff"
    assert "script-src 'self'" in CONTENT_SECURITY_POLICY and "unsafe-inline" not in CONTENT_SECURITY_POLICY


def test_cookies_are_httponly_and_samesite_strict(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        response = world.client.get("/")
        cookie = response.headers["set-cookie"].lower()
        assert "citeproof_csrf=" in cookie and "httponly" in cookie and "samesite=strict" in cookie


def test_every_post_form_carries_a_csrf_token(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    pid = world.services.runs.status(rid).project_id
    paths = ["/", f"/projects/{pid}"]
    # the detail page of a reference with proposed corrections has approve and reject forms
    report = world.services.runs.report(rid)
    corrected = sorted({c.record_id for c in report.result.corrections})
    assert corrected
    paths.append(f"/runs/{rid}/references/{corrected[0]}")
    seen = 0
    for path in paths:
        text, _checker = page(world.client, path)
        for form in re.findall(r"<form\b[^>]*>.*?</form>", text, flags=re.S):
            if 'method="post"' not in form:
                continue
            seen += 1
            assert re.search(r'<input type="hidden" name="csrf_token" value="[0-9a-f]{64}">', form), form[
                :300
            ]
    assert seen >= 4


def test_run_overview(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    text, _checker = page(world.client, f"/runs/{rid}")
    report = world.services.runs.report(rid)
    assert "Run 1 of refs" in text
    assert report.manifest.result_hash[:12] in text
    # the run navigation lists the run pages the app serves, with counts
    assert re.search(rf'<a href="/runs/{rid}" aria-current="page">Overview</a>', text)
    assert f'<a href="/runs/{rid}/references">References</a><span class="count">40</span>' in text
    # verdict table: one row per verdict that occurs, the rest collapsed into one line
    counts: dict[Verdict, int] = {}
    for v in report.result.verifications:
        counts[v.verdict] = counts.get(v.verdict, 0) + 1
    for verdict, _n in counts.items():
        assert f"/references?verdict={verdict.value}" in text
    absent = [v for v in Verdict if v not in counts]
    if absent:
        assert "No records:" in text
    # issue counts per category and the baseline comparison
    assert "Issues by category" in text and "Compared with the baseline" in text
    # downloads through the REST API, and the manifest
    for fmt in ("html", "json", "sarif", "csv", "bib-corrected", "bib-review", "diff"):
        assert f"/api/v1/runs/{rid}/exports/{fmt}" in text
    assert "Run manifest" in text and report.manifest.config_hash in text


def test_findings_with_a_count_of_zero_are_collapsed_into_one_line(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    text, _ = page(world.client, f"/runs/{rid}")
    # the scenario has no uncited references (a .bib alone) and no expression of concern
    rows = re.findall(r'<tr data-finding="([a-z_]+)">', text)
    assert "likely_fabricated" in rows
    none_lines = re.findall(r'<tr class="findings-none"[^>]*>\s*<td colspan="3">(.*?)</td>', text, flags=re.S)
    assert none_lines, "zero-count findings are not collapsed"
    joined = " ".join(none_lines)
    assert joined.count("<strong>None:</strong>") >= 1
    for code in rows:
        assert code.replace("_", " ") not in joined.lower()
    # a collapsed finding has no row of its own
    assert len(rows) == len(set(rows))


def test_the_report_summary_collapses_zero_count_findings_too(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    html = world.client.get(f"/api/v1/runs/{rid}/exports/html").text
    assert 'class="findings-none"' in html
    assert re.search(r"No [a-z ,-]+", html)


def test_references_table_and_filters(finished: tuple[ApiWorld, str]) -> None:
    """One row per publication, the same population as the report and the overview."""
    from citeproof.report.html_report import build_view

    world, rid = finished
    report = world.services.runs.report(rid)
    view = build_view(report)
    n = len(view.publications)
    text, checker = page(world.client, f"/runs/{rid}/references")
    assert f"{n} publications from 40 records." in text
    rows = re.findall(r'<th scope="row"><a[^>]* href="/runs/[^"]+/references/[0-9a-f]{16}:\d+"', text)
    assert len(rows) == n
    table = next(a for t, a in checker.tags if t == "table" and a.get("id") == "references-table")
    assert {"data-sortable", "data-keynav", "data-filterable"} <= set(table)
    # locations are shown as the user knows the file (the upload folder is left out)
    assert ">refs.bib:2:1<" in text
    assert 'title="uploads/' in text
    # the navigation counts publications too
    assert re.search(r'>References</a><span class="count">' + str(n) + "<", text)

    fabricated, _ = page(world.client, f"/runs/{rid}/references?verdict=LIKELY_FABRICATED")
    expected = sum(1 for p in view.publications if p.verdict is Verdict.LIKELY_FABRICATED)
    assert f"{expected} of {n} publications match." in fabricated
    assert ">Clear</a>" in fabricated

    by_key, _ = page(world.client, f"/runs/{rid}/references?q=wakefield1998")
    assert f"2 of {n} publications match." in by_key

    none, _ = page(world.client, f"/runs/{rid}/references?q=no-such-key-anywhere")
    assert "No reference matches the filter." in none

    errors, _ = page(world.client, f"/runs/{rid}/references?severity=error")
    assert f"of {n} publications match." in errors


def test_reference_detail(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    report = world.services.runs.report(rid)
    record = next(r for r in report.result.records if r.key == "wakefield1998")
    text, _checker = page(world.client, f"/runs/{rid}/references/{record.record_id}")
    assert "wakefield1998" in text
    assert "Field-by-field comparison" in text
    assert "Retracted" in text
    assert "In the registry record" in text
    assert re.search(r"<h1>.*wakefield1998.*</h1>", text)
    # the comparison table has row headers for each field
    assert '<th scope="row" class="mono nowrap">title</th>' in text


def test_unknown_run_and_record_are_html_404_pages(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    text, _ = page(world.client, "/runs/nope", status=404)
    assert "Not found" in text and "Go to the projects" in text
    text, _ = page(world.client, f"/runs/{rid}/references/0000000000000000:1", status=404)
    assert "Not found" in text
    text, _ = page(world.client, "/projects/0000000000000000", status=404)


def test_a_finished_run_progress_page_redirects_to_the_overview(finished: tuple[ApiWorld, str]) -> None:
    world, rid = finished
    response = world.client.get(f"/runs/{rid}/progress", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == f"/runs/{rid}"
    data = world.client.get(f"/runs/{rid}/progress.json").json()
    assert data == {
        "status": "finished",
        "done": data["done"],
        "total": data["total"],
        "text": "The check has finished.",
        "href": f"/runs/{rid}",
    }


def test_static_assets_are_served(finished: tuple[ApiWorld, str]) -> None:
    world, _ = finished
    for name in (
        "css/citeproof.css",
        "css/app.css",
        "js/table.js",
        "js/keys.js",
        "js/upload.js",
        "js/progress.js",
    ):
        response = world.client.get(f"/static/{name}")
        assert response.status_code == 200, name
        assert len(response.content) > 100


FOOTER_LINE = (
    '<p class="tagline">Made with <span aria-hidden="true">&#x2665;&#xFE0E;</span>'
    '<span class="visually-hidden">love</span> for researchers around the world</p>'
)


def test_every_page_footer_carries_the_closing_line_and_meta(finished: tuple[ApiWorld, str]) -> None:
    from citeproof.core import hashing

    world, rid = finished
    pid = world.services.runs.status(rid).project_id
    detail = _record_link(world.client.get(f"/runs/{rid}/references").text)
    paths = (
        "/",
        f"/projects/{pid}",
        f"/runs/{rid}",
        f"/runs/{rid}/references",
        f"/runs/{rid}/diagnostics",
        detail,
        "/runs/nope",
    )
    meta = f'<meta name="generator-id" content="{hashing._DS_TAG.hex()}">'
    for path in paths:
        text = world.client.get(path, follow_redirects=False).text
        assert text.count(FOOTER_LINE) == 1, path
        footer = text[text.index('<footer class="site-footer">') :]
        assert FOOTER_LINE in footer, path
        # a single-user server runs the checks on the reader's own computer
        assert "Runs on this computer;" in footer, path
        assert text.count(meta) == 1, path
        assert text.index(meta) < text.index("</head>"), path
