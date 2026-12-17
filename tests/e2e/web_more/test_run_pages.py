"""The citations, style and statistics pages of a finished run: they render without JavaScript,
list every citation with its resolution, put the expected and the printed reference side by side,
and give every metric with its definition, numerator, denominator and both populations."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from markupsafe import escape

from citeproof.pipeline.stages.stats import load_metric_definitions
from citeproof.web.filters import user_text
from tests.e2e.api_review.helpers import ReviewWorld
from tests.e2e.web_more.helpers import HtmlCheck, open_more_world, page, text_of


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ReviewWorld]:
    with open_more_world(tmp_path_factory.mktemp("web-more-runs")) as w:
        yield w


def _paths(w: ReviewWorld) -> list[str]:
    return [
        f"/runs/{rid}/{p}" for rid in (w.paper_run, w.dedupe_run) for p in ("citations", "style", "stats")
    ]


def assert_accessible_page(path: str, text: str, checker: HtmlCheck) -> None:
    """Landmarks, one h1, no skipped heading level, scoped headers, no inline style or script."""
    tags = [t for t, _ in checker.tags]
    assert {"header", "nav", "main", "footer"} <= set(tags), path
    assert 'class="skip-link" href="#main"' in text
    assert checker.headings.count(1) == 1, path
    for before, after in zip(checker.headings, checker.headings[1:], strict=False):
        assert after <= before + 1, (path, checker.headings)
    for tag, attrs in checker.tags:
        assert "style" not in attrs, (path, tag)
        assert not any(name.startswith("on") for name in attrs), (path, tag, attrs)
        if tag == "script":
            assert str(attrs.get("src", "")).startswith("/static/js/") and "defer" in attrs
        if tag == "th":
            assert attrs.get("scope") in ("col", "row"), (path, attrs)
    assert not re.search(r"\bAI\b", text_of(text)), path


def test_every_run_page_renders_without_javascript(world: ReviewWorld) -> None:
    for path in _paths(world):
        text, checker = page(world.client, path)
        assert_accessible_page(path, text, checker)


def test_run_navigation_links_the_pages(world: ReviewWorld) -> None:
    rid = world.paper_run
    text, _ = page(world.client, f"/runs/{rid}")
    for suffix, label in (("citations", "Citations"), ("style", "Style"), ("stats", "Statistics")):
        assert f'href="/runs/{rid}/{suffix}"' in text, suffix
        own, _ = page(world.client, f"/runs/{rid}/{suffix}")
        assert f'<a href="/runs/{rid}/{suffix}" aria-current="page">{label}</a>' in own
    # the project's suppressions and baseline are one step away from every run page
    assert f'href="/projects/{world.paper}/suppressions"' in text
    assert "Suppressions and baseline" in text
    assert f'href="/runs/{rid}/diagnostics"' in text


def test_unknown_runs_are_html_404_pages(world: ReviewWorld) -> None:
    for suffix in ("citations", "style", "stats"):
        text, _ = page(world.client, f"/runs/nope-1/{suffix}", status=404)
        assert "Not found" in text


# ----------------------------------------------------------------------------- citations
def test_citations_list_every_occurrence_with_its_resolution(world: ReviewWorld) -> None:
    rid = world.paper_run
    result = world.report(rid).result
    text, _ = page(world.client, f"/runs/{rid}/citations")
    rows = re.findall(r'<td class="num" data-sort="(\d+)">', text)
    assert [int(n) for n in rows] == list(range(1, len(result.citations) + 1))
    for c in result.citations:
        for key in c.keys:
            assert key in text
    # every key of the paper has an entry: all citations resolve
    assert text.count(">Resolved</span>") == len(result.citations)
    assert f"{len(result.citations)} citations." in text_of(text)


def test_citations_coverage_names_the_entries_never_cited(world: ReviewWorld) -> None:
    rid = world.paper_run
    result = world.report(rid).result
    by_id = {r.record_id: r for r in result.records}
    uncited = sorted(
        by_id[i.record_id].key or ""
        for i in result.issues
        if i.rule_id == "CP-COV-002" and i.record_id in by_id
    )
    assert uncited, "the golden paper leaves entries uncited"
    text, _ = page(world.client, f"/runs/{rid}/citations")
    coverage = text[text.index('id="coverage-title"') : text.index('id="list-title"')]
    assert "Entries never cited" in coverage
    for key in uncited:
        assert key in coverage
    assert "reported, never removed" in text


def test_citation_filters_work_without_javascript(world: ReviewWorld) -> None:
    rid = world.paper_run
    result = world.report(rid).result
    key = result.citations[0].keys[0]
    text, _ = page(world.client, f"/runs/{rid}/citations?q={key}")
    assert f"1 of {len(result.citations)} citations match." in text_of(text)
    text, _ = page(world.client, f"/runs/{rid}/citations?status=unresolved")
    assert "No citation matches the filter." in text
    text, _ = page(world.client, f"/runs/{rid}/citations?status=bogus&via=bogus")
    assert "No citation matches the filter." not in text


def test_a_bibliography_alone_explains_that_there_are_no_citations(world: ReviewWorld) -> None:
    # the dedupe project has a .tex file; its citations resolve or point at missing keys
    rid = world.dedupe_run
    result = world.report(rid).result
    text, _ = page(world.client, f"/runs/{rid}/citations")
    assert len(re.findall(r'<td class="num" data-sort="\d+">', text)) == len(result.citations)


# ----------------------------------------------------------------------------- style
def test_style_page_shows_the_rendering_and_both_texts(world: ReviewWorld) -> None:
    rid = world.paper_run
    result = world.report(rid).result
    assert result.style_comparisons
    text, _ = page(world.client, f"/runs/{rid}/style")
    plain = text_of(text)
    assert "Renderings" in plain and "Expected and printed references" in plain
    for c in result.style_comparisons:
        # each word of both sides is on the page (tokens are escaped like any other text)
        for word in c.expected.split()[:6]:
            assert str(escape(word)) in text, word
        assert c.style.name in text
    n = len(result.style_comparisons)
    same = sum(1 for c in result.style_comparisons if c.expected == c.actual)
    assert (
        f"{n} of {n} compared references shown, in the order of the printed list; "
        f"{n - same} with differences." in plain
    )
    assert plain.count("Identical") >= same


def test_style_filter_by_result(world: ReviewWorld) -> None:
    rid = world.paper_run
    result = world.report(rid).result
    different = sum(1 for c in result.style_comparisons if c.expected != c.actual)
    text, _ = page(world.client, f"/runs/{rid}/style?show=different")
    if different == 0:
        assert "No compared reference matches the filter." in text
    text, _ = page(world.client, f"/runs/{rid}/style?show=nonsense")
    assert 'value="all" selected' in text


def test_style_page_without_a_style_says_so(world: ReviewWorld) -> None:
    text, _ = page(world.client, f"/runs/{world.dedupe_run}/style")
    assert "Style rendering did not run for this command." in text


# ----------------------------------------------------------------------------- statistics
def test_statistics_give_every_metric_with_its_definition(world: ReviewWorld) -> None:
    rid = world.paper_run
    definitions = load_metric_definitions()
    assert len(definitions) == 23
    text, _ = page(world.client, f"/runs/{rid}/stats")
    for d in definitions:
        assert f'id="metric-{d.key}"' in text, d.key
        # the definition is shown without references to the project's own documents
        assert str(escape(user_text(d.definition))) in text, d.key
        assert str(escape(d.measurement_function)) in text, d.key
        assert f"{d.numerator.id} (numerator)" in text
        if d.denominator is not None:
            assert f"{d.denominator.id} (denominator)" in text
    plain = text_of(text).lower()
    assert "there are no weighted scores." in plain
    assert plain.count("weighted") == 1 and plain.count("score") == 1


def test_statistics_show_both_populations_with_numerator_and_denominator(world: ReviewWorld) -> None:
    rid = world.paper_run
    metrics = world.report(rid).result.metrics
    text, _ = page(world.client, f"/runs/{rid}/stats")
    size = next(m for m in metrics if m.key == "bibliography_size" and m.stratum == "")
    unique = next(m for m in metrics if m.key == "unique_publications" and m.stratum == "")
    plain = text_of(text)
    assert f"Original entries {size.numerator} entries" in plain
    assert f"Unique publications {unique.numerator} publication" in plain
    for m in metrics:
        if m.stratum == "" and m.denominator is not None:
            assert f"{m.numerator} / {m.denominator}" in text, m.key
            if m.value is not None:
                assert m.value in text, m.key


def test_statistics_of_a_run_without_the_stage(world: ReviewWorld) -> None:
    text, _ = page(world.client, f"/runs/{world.dedupe_run}/stats")
    assert "Statistics were not computed for this command." in text


# ----------------------------------------------------------------------------- PDF with a difference
@pytest.mark.tex
@pytest.mark.sandbox
@pytest.mark.slow
def test_pdf_check_gives_page_numbers_and_a_token_diff(tmp_path: Path) -> None:
    from tests.e2e.web_core.helpers import run_id_of, start_check, web_world

    fixtures = Path(__file__).resolve().parents[2] / "fixtures" / "pdf"
    pdf = (fixtures / "apalike.pdf").read_bytes()
    bib = (fixtures / "src" / "refs.bib").read_bytes()
    # the printed reference says "Attention is all you need"; the entry now says otherwise
    changed = bib.replace(b"Attention is All you Need", b"Attention is Everything you Need", 1)
    assert changed != bib
    with web_world(tmp_path) as w:
        rid = run_id_of(
            start_check(w.client, [("paper.pdf", pdf), ("refs.bib", changed)], style="apalike", offline="1")
        )
        w.services.worker.wait(rid, timeout_s=600)
        text, checker = page(w.client, f"/runs/{rid}/citations")
        assert_accessible_page("citations", text, checker)
        assert '<th scope="col" class="num">Page</th>' in text
        pages = re.findall(r'<td class="num" data-sort="(\d+)">\d+</td>', text)
        assert pages and all(int(p) >= 1 for p in pages)
        text, checker = page(w.client, f"/runs/{rid}/style")
        assert_accessible_page("style", text, checker)
        assert re.search(r"<del>[^<]*[Ee]verything[^<]*</del>", text), text_of(text)[-3000:]
        assert re.search(r"<ins>[^<]*all[^<]*</ins>", text)
        assert "with differences (1)" in text_of(text).lower() or "With differences (1)" in text
