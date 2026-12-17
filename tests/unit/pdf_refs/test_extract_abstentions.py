# ruff: noqa: RUF001
"""End-to-end extraction cases where the printed text does not settle a value: the value is
reported below HIGH, or the citation is left unresolved, instead of being guessed.

Every case is a minimised document modelled on a benchmark item (dev and validation) that
came out wrong at HIGH confidence.
"""

from __future__ import annotations

from dataclasses import replace

from citeproof.extract.pdf.raw import PdfStatus, RawPdf
from citeproof.extract.pdf.selfcheck import PdfExtraction, extract_pdf, is_symbol_font
from citeproof.model.enums import Confidence
from tests.unit.pdf_layout.helpers import ENGINES, raw_page
from tests.unit.pdf_refs.oracle import wordlist
from tests.unit.pdf_refs.synth import INDENT, LEFT, PITCH, TOP, L, document, heading, line_glyphs

MATH_SYMBOLS = "PEYLOY+TeX-matha10"


def _extract(raw: RawPdf) -> PdfExtraction:
    return extract_pdf(raw, wordlist())


def _field(x: PdfExtraction, ordinal: int, name: str) -> tuple[str | None, Confidence, tuple[str, ...]]:
    e = x.entries[ordinal - 1]
    for f in e.fields:
        if f.name == name:
            return f.value, f.uncertainty.confidence, f.uncertainty.reasons
    raise AssertionError(f"no {name} in entry {ordinal}")


def test_citations_name_the_printed_number_not_the_position() -> None:
    # arxiv-1311.2524: an entry missing from the list moved every later citation onto the
    # entry after the one it names
    refs = [
        L("[1] Alice Smith. First paper title here. Journal A, 2019."),
        L("[2] Bob Jones. Second paper title here. Journal B, 2020."),
        L("[4] Carol White. Fourth paper title here. Journal C, 2021."),
        L("continued text of the fourth entry, pages 1–9.", x0=LEFT + INDENT),
    ]
    x = _extract(document([[L("See [1], [2], then [3] and [4]."), heading(), *refs]]))
    assert [e.number for e in x.entries] == [1, 2, 4]
    by_text = {c.text: c for c in x.citations}
    assert by_text["[4]"].entries == (3,)
    assert by_text["[4]"].uncertainty.confidence is Confidence.HIGH
    three = by_text["[3]"]
    assert three.entries == ()
    assert three.uncertainty.confidence is Confidence.LOW
    assert "citation_target_unresolved" in three.uncertainty.reasons
    assert by_text["[1]"].entries == (1,) and by_text["[2]"].entries == (2,)


def test_a_numbered_list_without_gaps_resolves_by_number_as_before() -> None:
    refs = [
        L("[1] Alice Smith. First paper title here. Journal A, 2019."),
        L("[2] Bob Jones. Second paper title here. Journal B, 2020."),
        L("[3] Carol White. Third paper title here. Journal C, 2021."),
    ]
    x = _extract(document([[L("See [1], [2] and [3]."), heading(), *refs]]))
    assert [c.entries for c in x.citations] == [(1,), (2,), (3,)]
    assert all(c.uncertainty.confidence is Confidence.HIGH for c in x.citations)


def _symbol_doc() -> RawPdf:
    # arxiv-1903.10686 [AM20]: "SL(2, C)" set with parentheses from TeX-matha, whose Unicode
    # map gives "p" and "q"
    body = [L("A sheaf model is in [1] and a second result in [2].")]
    refs = [
        L("[1] Mohammed Abouzaid and Ciprian Manolescu. A sheaf-theoretic model for SLp2, Cq Floer"),
        L("homology. J. Eur. Math. Soc., 22(11):3641–3695, 2020.", x0=LEFT + INDENT),
        L("[2] Alice Smith. A plain model for Floer homology. J. Topol., 3(2):1–9, 2019."),
    ]
    lines = [*body, heading(), *refs]
    glyphs = []
    for k, ln in enumerate(lines):
        gs = line_glyphs(ln, TOP + PITCH * k)
        if ln.text.startswith("[1] Mohammed"):
            at = ln.text.replace(" ", "")
            p_index = at.index("SLp2") + 2
            q_index = at.index("Cq") + 1
            gs = [replace(g, font=MATH_SYMBOLS) if i in (p_index, q_index) else g for i, g in enumerate(gs)]
        glyphs.extend(gs)
    page = raw_page(glyphs)
    return RawPdf(
        sha256="0" * 64,
        size_bytes=1,
        status=PdfStatus.OK,
        page_count=1,
        pages=(page,),
        engines=ENGINES,
    )


def test_a_letter_from_a_math_symbol_font_lowers_the_field() -> None:
    x = _extract(_symbol_doc())
    value, conf, reasons = _field(x, 1, "title")
    assert value is not None and "SLp2, Cq" in value
    assert conf is Confidence.MEDIUM and "math_symbol_glyph" in reasons
    assert "math_symbol_glyph" in x.entries[0].uncertainty.reasons
    assert _field(x, 1, "author")[1] is Confidence.HIGH
    assert _field(x, 2, "title")[1] is Confidence.HIGH


def test_symbol_fonts_are_told_from_math_letter_fonts() -> None:
    assert is_symbol_font("PEYLOY+TeX-matha10")
    assert is_symbol_font("ABCDEF+CMSY10")
    assert is_symbol_font("CMEX10")
    assert not is_symbol_font("ABCDEF+CMMI10")
    assert not is_symbol_font("SWPHSQ+MSBM10")
    assert not is_symbol_font("ABCDEF+SFRM1000")


def test_an_entry_holding_another_entry_number_is_low() -> None:
    # arxiv-1311.2524 [30]: a line of the other column ("[31] X. Ren ...") was read into it
    refs = [
        L("[1] Alice Smith. First paper title here. Journal A, 2019."),
        L("[2] Aude Oliva. Modeling the shape of the scene: [3] Xiaofeng Ren. Histograms of codes."),
        L("In CVPR, 2013.", x0=LEFT + INDENT),
        L("[4] Carol White. Fourth paper title here. Journal C, 2021."),
    ]
    x = _extract(document([[L("See [1], [2] and [4]."), heading(), *refs]]))
    assert [e.number for e in x.entries] == [1, 2, 4]
    merged = x.entries[1]
    assert merged.uncertainty.confidence is Confidence.LOW
    assert "column_order_uncertain" in merged.uncertainty.reasons
    assert all(
        f.uncertainty.confidence.rank <= Confidence.LOW.rank for f in merged.fields if f.name != "label"
    )
    assert x.entries[0].uncertainty.confidence is Confidence.HIGH
    assert _field(x, 1, "title")[1] is Confidence.HIGH
