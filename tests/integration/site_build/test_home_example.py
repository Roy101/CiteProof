"""The example on the home page is the real output of a committed test scenario, rendered when
the site is built: its board adds up, its sentence is the report's own, and the page keeps a
single blue primary action."""

from __future__ import annotations

import html
import re
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]


def _main(page: str) -> str:
    return page[page.index("<main") : page.index("</main>")]


def test_home_page_example_is_the_replayed_run(site: ModuleType, full_bundle: dict[str, bytes]) -> None:
    page = full_bundle["index.html"].decode()
    example = site.example_run(ROOT.resolve())
    assert 'class="tally-row is-error"' in page
    title = re.search(r'<h3 id="example-board-title" class="tally-title">(\d+) publications?</h3>', page)
    assert title is not None
    counts = [int(n) for n in re.findall(r'<li class="tally-row is-[a-z]+" data-count="(\d+)">', page)]
    assert counts and sum(counts) == int(title.group(1)) == example.publications
    headline = re.search(r'<h3 class="headline"><span[^>]*>([^<]+)</span></h3>', page)
    assert headline is not None and html.unescape(headline.group(1)) == example.headline_key
    assert example.result_hash[:16] in page and "Example" in page
    assert _main(page).count('class="button primary"') == 1


def test_example_run_is_the_red_board_of_the_scenario(site: ModuleType) -> None:
    example = site.example_run(ROOT.resolve())
    assert example.headline_tone == "error"
    assert sum(row[2] for row in example.board) == example.publications
    assert example.as_of == "2026-12-11"


def test_home_page_without_the_browser_edition_keeps_one_primary_action(
    default_bundle: dict[str, bytes],
) -> None:
    page = default_bundle["index.html"].decode()
    assert "The browser edition is not part of this build" in page
    assert _main(page).count('class="button primary"') == 1
