"""Reading the committed fixture PDFs: pages, labels, glyphs, links and named destinations."""

from __future__ import annotations

import hashlib

import pypdfium2.version as pdfium_version
import pytest

from citeproof.adapters.pdf.plumber import engine_versions, read_pdf
from citeproof.extract.pdf.raw import LinkKind, PageStatus, PdfStatus, RawChar, RawPage, RawPdf
from tests.integration.pdf_adapters.corpus_support import (
    FIXTURES,
    HYPERREF,
    NAMES,
    NO_HYPERREF,
    meta,
    read_fixture,
)


def _text(page: RawPage) -> str:
    return "".join(c.text for c in page.chars)


def _all_text(raw: RawPdf) -> str:
    return "".join(_text(p) for p in raw.pages)


@pytest.mark.parametrize("name", NAMES)
def test_fixture_reads_with_expected_pages_and_labels(name: str) -> None:
    raw = read_fixture(name)
    m = meta(name)
    assert raw.status is PdfStatus.OK
    assert raw.encrypted is False
    assert raw.page_count == m["pages"]
    assert [p.number for p in raw.pages] == list(range(1, m["pages"] + 1))
    assert list(raw.page_labels) == m["page_labels"]
    assert all(p.status is PageStatus.OK for p in raw.pages)
    assert all(p.dropped_glyphs == 0 for p in raw.pages)
    assert raw.sha256 == hashlib.sha256((FIXTURES / f"{name}.pdf").read_bytes()).hexdigest()


@pytest.mark.parametrize("name", [n for n in NAMES if n != "image_only"])
def test_text_fixtures_have_a_text_layer_and_no_unexpected_diagnostics(name: str) -> None:
    raw = read_fixture(name)
    assert raw.has_text_layer
    expected = {"pdf.outside_page_box"} if "outside_page_box" in meta(name)["features"] else set()
    assert {d.code for d in raw.diagnostics} == expected


def test_image_only_fixture_reports_no_text_layer() -> None:
    raw = read_fixture("image_only")
    assert raw.status is PdfStatus.OK
    assert not raw.has_text_layer
    assert [(d.code, d.args) for d in raw.diagnostics] == [("pdf.no_text_layer", {"pages": "1"})]
    assert raw.pages[0].chars == ()


@pytest.mark.parametrize("name", NAMES)
def test_chars_are_in_stream_order_with_integer_centipoints(name: str) -> None:
    raw = read_fixture(name)
    for page in raw.pages:
        indexes = [c.index for c in page.chars]
        assert indexes == sorted(set(indexes))
        for c in page.chars:
            for v in (c.x0, c.top, c.x1, c.bottom, c.size):
                assert type(v) is int
            assert c.x0 <= c.x1 and c.top <= c.bottom
            assert c.font  # every glyph names its font


@pytest.mark.parametrize("name", HYPERREF)
def test_cite_destinations_match_the_reference_count(name: str) -> None:
    raw = read_fixture(name)
    cites = raw.cite_destinations
    assert len(cites) == meta(name)["references"]
    assert all(d.page is not None and d.view == "XYZ" for d in cites)
    assert all(d.x is not None and d.top is not None for d in cites)
    # every cite.* link resolves to one of the destinations
    names = {d.name for d in cites}
    links = [ln for p in raw.pages for ln in p.links if ln.is_cite]
    assert links
    for ln in links:
        assert ln.kind is LinkKind.NAMED
        assert ln.dest_name in names
        dest = raw.destination(ln.dest_name or "")
        assert dest is not None
        assert (ln.dest_page, ln.dest_x, ln.dest_top) == (dest.page, dest.x, dest.top)
    # every reference is linked at least once, except members inside a compressed range
    # such as IEEEtran's "[3]-[6]", where only the end points carry links
    linked = {ln.dest_name for ln in links}
    if "cite_ranges" in meta(name)["features"]:
        assert linked <= names
    else:
        assert linked == names


@pytest.mark.parametrize("name", NO_HYPERREF)
def test_fixtures_without_hyperref_have_no_anchors(name: str) -> None:
    raw = read_fixture(name)
    assert raw.cite_destinations == ()
    assert all(ln.dest_name is None for p in raw.pages for ln in p.links)


def _nearest_glyph_distance(page: RawPage, x: int, top: int) -> int:
    def dist(c: RawChar) -> int:
        dx = max(c.x0 - x, 0, x - c.x1)
        dy = max(c.top - top, 0, top - c.bottom)
        return max(dx, dy)

    return min(dist(c) for c in page.chars if not c.text.isspace())


@pytest.mark.parametrize("name", HYPERREF)
def test_cite_destinations_point_at_the_reference_entries(name: str) -> None:
    """A hyperref cite destination sits just above or beside the first glyph of its entry.

    This holds in the shared page frame for every page geometry, including the rotated page
    of ``page_geometry``, so it checks the destination coordinate transform.
    """
    raw = read_fixture(name)
    for d in raw.cite_destinations:
        assert d.page is not None and d.x is not None and d.top is not None
        page = raw.page(d.page)
        assert page is not None
        # within 40 pt of some glyph of the target page (natbib puts the anchor one line above)
        assert _nearest_glyph_distance(page, d.x, d.top) <= 4000, d.name


@pytest.mark.parametrize("name", HYPERREF)
def test_link_rectangles_cover_their_citation_glyphs(name: str) -> None:
    raw = read_fixture(name)
    for page in raw.pages:
        for ln in page.links:
            if not ln.is_cite:
                continue
            inside = [
                c
                for c in page.chars
                if ln.bbox.x0 - 100 <= (c.x0 + c.x1) // 2 <= ln.bbox.x1 + 100
                and ln.bbox.top - 100 <= (c.top + c.bottom) // 2 <= ln.bbox.bottom + 100
            ]
            assert inside, (name, page.number, ln.dest_name)


def test_compressed_ranges_and_reference_list_across_pages() -> None:
    raw = read_fixture("unsrt_cite")
    text = _all_text(raw)
    assert "[1\u20134]" in text
    ref_pages = {d.page for d in raw.cite_destinations}
    assert ref_pages == {3, 4}


def test_unicode_names_survive_reading() -> None:
    text = _all_text(read_fixture("unicode_names"))
    for name in (
        "Jürgen",
        "Müller",
        "Loïc",
        "Barrault",
        "García",
        "Παπαδόπουλος",
        "Γιώργος",
        "王",
        "Øystein",
    ):
        assert name in text, name
    bl = _all_text(read_fixture("biblatex_authoryear"))
    assert "Οικονόμου" in bl and "中文参考文献的抽取测试" in bl


def test_ot1_accents_stay_separate_glyphs_for_the_char_normalizer() -> None:
    page_texts = [_text(p) for p in read_fixture("vancouver").pages]
    assert any("M¨uller" in t for t in page_texts)


def test_broken_dois_yield_one_uri_link_per_line() -> None:
    raw = read_fixture("plainnat_twocol")
    uri_links = [ln for p in raw.pages for ln in p.links if ln.kind is LinkKind.URI]
    by_uri: dict[str, int] = {}
    for ln in uri_links:
        assert ln.uri is not None and ln.uri.startswith("https://doi.org/10.")
        by_uri[ln.uri] = by_uri.get(ln.uri, 0) + 1
    assert any(n >= 2 for n in by_uri.values())


def test_roman_front_matter_labels() -> None:
    raw = read_fixture("roman_frontmatter")
    assert raw.page_labels == ("i", "ii", "1", "2")


def test_superscript_citations_are_raised_and_linked() -> None:
    raw = read_fixture("superscript_cite")
    page = raw.pages[0]
    links = [ln for ln in page.links if ln.is_cite]
    assert links
    for ln in links:
        glyphs = [
            c for c in page.chars if ln.bbox.x0 <= (c.x0 + c.x1) // 2 <= ln.bbox.x1 and c.text.isdigit()
        ]
        assert glyphs and all(c.size < 1000 for c in glyphs)


def test_fullwidth_float_shares_the_reference_page() -> None:
    raw = read_fixture("fullwidth_float")
    last = raw.pages[-1]
    assert "Baseline" in _text(last)
    assert any(d.page == last.number for d in raw.cite_destinations)


def test_page_geometry_outside_box_and_rotation() -> None:
    raw = read_fixture("page_geometry")
    p1, p2 = raw.pages
    # CropBox [150 150 520 700] inside a letter MediaBox
    assert (p1.width, p1.height, p1.rotation) == (37000, 55000, 0)
    assert (p1.mediabox.x0, p1.mediabox.top, p1.mediabox.x1, p1.mediabox.bottom) == (
        -15000,
        -9200,
        46200,
        70000,
    )
    outside = [c for c in p1.chars if "outside_page_box" in c.reasons]
    inside = [c for c in p1.chars if "outside_page_box" not in c.reasons]
    assert outside and inside
    for c in outside:
        assert c.x0 < 0 or c.top < 0 or c.x1 > p1.width or c.bottom > p1.height
    assert any(c.x0 < 0 for c in outside)  # negative coordinates are kept, not clipped
    for c in inside:
        assert c.x0 >= 0 and c.x1 <= p1.width and c.top >= 0 and c.bottom <= p1.height
    assert [(d.code, d.location.pdf_page if d.location else None) for d in raw.diagnostics] == [
        ("pdf.outside_page_box", 1)
    ]
    # page 2: /Rotate 90 turns the letter page into landscape and the text runs downwards
    assert (p2.width, p2.height, p2.rotation) == (79200, 61200, 90)
    assert p2.chars and not any(c.upright for c in p2.chars if not c.text.isspace())
    assert all(d.page == 2 for d in raw.cite_destinations)


def test_page_geometry_links_point_to_the_rotated_page() -> None:
    raw = read_fixture("page_geometry")
    links = [ln for ln in raw.pages[0].links if ln.is_cite]
    assert [ln.dest_page for ln in links] == [2, 2]


def test_engines_are_recorded() -> None:
    raw = read_fixture("unsrt_cite")
    assert raw.engines == engine_versions()
    assert raw.engines.pdfium == str(pdfium_version.PDFIUM_INFO)
    assert raw.engines.pypdfium2 == str(pdfium_version.PYPDFIUM_INFO)
    assert raw.engines.pdfplumber and raw.engines.pdfminer


@pytest.mark.parametrize("name", ["unsrt_cite", "page_geometry", "biblatex_authoryear"])
def test_canonical_json_round_trips_and_rereading_is_identical(name: str) -> None:
    raw = read_fixture(name)
    again = read_pdf((FIXTURES / f"{name}.pdf").read_bytes())
    assert again == raw
    assert again.canonical_hash() == raw.canonical_hash()
    assert RawPdf.model_validate_json(raw.canonical_json()) == raw
