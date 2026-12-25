"""The run page and the corrections page of a pasted list read in a style checked by DOI only
(the shipped configuration for APA, EVALUATION.md section 13.30). Kept apart from
``test_reference_list.py``, whose module fixture reads every list in full.

Registry answers come from :class:`tests.support.paste_world.PasteWorld`; nothing is contacted."""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest

from citeproof.report import reflist_exports as rx
from tests.e2e.api_core.helpers import isolated_environment
from tests.e2e.web_core.test_reference_list import World, _world
from tests.unit.report_html.helpers import check_html

pytestmark = [pytest.mark.e2e]


@pytest.fixture(scope="module")
def doi_only_world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    base = tmp_path_factory.mktemp("reflist-web-doi-only")
    with pytest.MonkeyPatch.context() as mp, isolated_environment(base / "home"):
        w = _world(base, mp)
        try:
            yield w
        finally:
            w.services.close()


def test_a_doi_only_list_says_so_once_and_names_references_without_a_doi(doi_only_world: World) -> None:
    html = doi_only_world.client.get(f"/runs/{doi_only_world.run_id}").text
    # once on the page (the hidden problems file for copying opens with it too)
    shown = re.sub(r"<textarea.*?</textarea>", "", html, flags=re.S)
    assert shown.count(rx.DOI_ONLY_STYLE_NOTE.split(":")[0]) == 1
    assert "Read as APA (detected)." in html
    assert "(detected) (" not in html and ") (detected)" not in html
    assert f">{rx.NO_DOI_LABEL}<" in html
    assert rx.UNREADABLE_LABEL not in html
    assert "refs.txt, line" in html and "uploads/" not in html
    # the sentence agrees with the table: no DOI, not "could not be read"; the status line says
    # what kind of check this was, and the "checked by DOI only" rule is not said twice in bold
    rest = html.split('class="headline-rest">', 1)[1].split("</p>", 1)[0]
    assert "could not be read" not in rest
    assert "2 have no DOI, so they were not looked up" in rest
    assert "DOI-only check," in html and "Full check," not in html
    assert f"<strong>{rx.FULL_CHECK_ADD}</strong>" not in html
    assert shown.count("checked by DOI only") <= 2


def test_the_corrections_page_of_a_doi_only_list_writes_nothing_in(doi_only_world: World) -> None:
    response = doi_only_world.client.get(f"/runs/{doi_only_world.run_id}/corrections")
    assert response.status_code == 200
    assert check_html(response.content).errors == []
    text = response.text
    assert "applies them" not in text
    assert "Not changed: compare by hand" in text
    assert "Changed in the corrected list" not in text
    assert "waits for a decision" not in text
    assert "compare by hand" in text
    # no .bib was checked: no .bib downloads and no word of .bib fixes
    assert "automatic fixes of the .bib entries" not in text
    assert "review .bib export" not in text
