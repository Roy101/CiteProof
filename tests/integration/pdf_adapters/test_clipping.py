"""Text hidden by a clipping region is marked by the reader and left out by the layout.

Minimised from glossa-27783 (page 5): the figure there is an included PDF page cut down to
its drawing by the form XObject's ``/BBox``; the rest of that page's text (a draft of the
article itself, with "(Halle 1995; Sagey 1986)" and "(see Bellugi & Klima 1976; ...)") is
still in the content stream, partly inside the page box. Read as page text, it produced
citations printed nowhere in the document.
"""

from __future__ import annotations

from citeproof.adapters.pdf.plumber import read_pdf
from citeproof.extract.pdf.chars import is_hidden, normalize_page
from citeproof.extract.pdf.layout import analyze_layout
from citeproof.extract.pdf.raw import RawPage
from tests.integration.pdf_adapters.pdfgen import Page, build_pdf

CLIPPED = "outside_clip_path"


def _words(page: RawPage, reason: str | None) -> str:
    """The text of the glyphs that carry ``reason`` (``None``: that carry no clip reason)."""
    if reason is None:
        return "".join(c.text for c in page.chars if CLIPPED not in c.reasons)
    return "".join(c.text for c in page.chars if reason in c.reasons)


def test_clip_path_hides_text_outside_it_until_the_state_is_restored() -> None:
    content = (
        b"q 72 600 200 100 re W n "
        b"BT /F1 12 Tf 80 650 Td (Visible) Tj ET "
        b"BT /F1 12 Tf 400 650 Td (Hidden) Tj ET "
        b"Q "
        b"BT /F1 12 Tf 400 500 Td (After) Tj ET"
    )
    raw = read_pdf(build_pdf([Page(raw_content=content)]))
    page = raw.pages[0]
    assert _words(page, CLIPPED) == "Hidden"
    assert _words(page, None) == "VisibleAfter"


def test_form_bbox_hides_the_rest_of_an_included_page() -> None:
    # the form is placed at (100, 400); its BBox keeps 200 x 100 points of it
    form = (
        b"BT /F1 10 Tf 10 50 Td (Drawing label) Tj ET "
        b"BT /F1 10 Tf 10 300 Td ((Halle 1995; Sagey 1986)) Tj ET "
        b"BT /F1 10 Tf 10 -350 Td ((see Bellugi & Klima 1976)) Tj ET"
    )
    content = b"BT /F1 12 Tf 72 720 Td (Body text) Tj ET q 1 0 0 1 100 400 cm /Fm1 Do Q"
    raw = read_pdf(build_pdf([Page(raw_content=content, forms={"Fm1": ((0, 0, 200, 100), form)})]))
    page = raw.pages[0]
    assert _words(page, CLIPPED) == "(Halle 1995; Sagey 1986)(see Bellugi & Klima 1976)"
    assert _words(page, None) == "Body textDrawing label"
    # the clipped citation lies inside the page box, the other one below it
    halle = next(c for c in page.chars if c.text == "H")
    assert 0 <= halle.top <= page.height and "outside_page_box" not in halle.reasons


def test_clip_inside_a_form_is_intersected_with_its_bbox() -> None:
    form = (
        b"q 0 0 50 100 re W n "
        b"BT /F1 10 Tf 5 50 Td (Kept) Tj ET "
        b"BT /F1 10 Tf 120 50 Td (Cut) Tj ET "
        b"Q "
        b"BT /F1 10 Tf 120 20 Td (Back) Tj ET"
    )
    content = b"q 1 0 0 1 100 400 cm /Fm1 Do Q BT /F1 12 Tf 72 100 Td (Page) Tj ET"
    raw = read_pdf(build_pdf([Page(raw_content=content, forms={"Fm1": ((0, 0, 200, 100), form)})]))
    page = raw.pages[0]
    assert _words(page, CLIPPED) == "Cut"
    assert _words(page, None) == "KeptBackPage"


def test_unclipped_page_has_no_clip_reasons() -> None:
    raw = read_pdf(build_pdf([Page(lines=[(72, 700, 12, "Plain text")])]))
    assert all(not c.reasons for c in raw.pages[0].chars)


def test_layout_leaves_out_hidden_glyphs() -> None:
    form = b"BT /F1 10 Tf 10 50 Td (Label) Tj ET BT /F1 10 Tf 10 300 Td ((Halle 1995)) Tj ET"
    content = (
        b"BT /F1 12 Tf 72 720 Td (Body text) Tj ET q 1 0 0 1 100 400 cm /Fm1 Do Q "
        b"BT /F1 12 Tf 700 300 Td (Beyond the page) Tj ET"
    )
    raw = read_pdf(build_pdf([Page(raw_content=content, forms={"Fm1": ((0, 0, 200, 100), form)})]))
    page = raw.pages[0]
    beyond = [c for c in page.chars if c.x0 > page.width]
    assert beyond and all(is_hidden(c, page.width, page.height) for c in beyond)
    chars = normalize_page(page).chars
    assert "".join(c.text for c in chars) == "Body textLabel"
    text = " ".join(ln.text for ln in analyze_layout(raw).lines)
    assert "Halle" not in text and "Beyond" not in text


def test_glyph_straddling_the_page_edge_is_kept() -> None:
    # "Edge" starts 4 pt left of the CropBox: its first glyph straddles the edge
    page_def = Page(lines=[(32, 700, 12, "Edge text")], cropbox=(36, 36, 576, 756))
    raw = read_pdf(build_pdf([page_def]))
    page = raw.pages[0]
    first = page.chars[0]
    assert "outside_page_box" in first.reasons
    assert not is_hidden(first, page.width, page.height)
    assert "".join(c.text for c in normalize_page(page).chars).startswith("Edge")
