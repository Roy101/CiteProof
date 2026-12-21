"""The accessibility audit over the pages of a pasted reference list: the run page with its
Reference list and Corrected list sections (checkboxes, filter, copy and download controls, the
corrected text), the other pages of that run, the project page of a list-only project, the HTML
report's reference-list section, and the paste panel of the browser edition.

Registry answers come from :class:`tests.support.paste_world.PasteWorld`; nothing is contacted."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.api_core.helpers import isolated_environment
from tests.e2e.web_a11y.audit import audit_page
from tests.e2e.web_core.test_reference_list import World, _world
from tests.support.full_reading import full_reading

pytestmark = [pytest.mark.e2e]

ROOT = Path(__file__).resolve().parents[3]

#: Pages of the list run, below ``/runs/{rid}``.
RUN_PAGES = ("", "/references", "/issues", "/corrections", "/diagnostics")


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    base = tmp_path_factory.mktemp("reflist-a11y")
    # the run page of a list read in full; the shipped DOI-only cap is tested apart
    with pytest.MonkeyPatch.context() as mp, isolated_environment(base / "home"), full_reading():
        w = _world(base, mp)
        try:
            yield w
        finally:
            w.services.close()


def _passes(where: str, html: str) -> None:
    problems = audit_page(html)
    assert problems == [], f"{where}:\n  " + "\n  ".join(problems)


@pytest.mark.parametrize("page", RUN_PAGES)
def test_list_run_pages_pass_the_audit(world: World, page: str) -> None:
    path = f"/runs/{world.run_id}{page}"
    response = world.client.get(path)
    assert response.status_code == 200, path
    _passes(path, response.text)


def test_the_run_page_audit_covers_the_list_controls(world: World) -> None:
    html = world.client.get(f"/runs/{world.run_id}").text
    for marker in ('id="reference-list"', "data-reflist-use=", "data-reflist-filters", "<textarea"):
        assert marker in html


def test_list_project_page_passes_the_audit(world: World) -> None:
    project = world.services.runs.status(world.run_id).project_id
    path = f"/projects/{project}"
    response = world.client.get(path)
    assert response.status_code == 200
    _passes(path, response.text)


def test_the_list_report_passes_the_audit(world: World) -> None:
    response = world.client.get(f"/api/v1/runs/{world.run_id}/exports/html")
    assert response.status_code == 200
    assert 'id="reference-list"' in response.text
    _passes("report of the list run", response.text)


def test_the_browser_paste_panel_passes_the_audit() -> None:
    html = (ROOT / "site" / "browser" / "index.html").read_text(encoding="utf-8")
    assert 'id="pasted"' in html
    _passes("site/browser/index.html", html)
