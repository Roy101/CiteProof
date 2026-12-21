"""Layout: gutters, XY-cut bands, merging, reading order, headers/footers and floats."""

from __future__ import annotations

from collections.abc import Sequence

from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.extract.pdf.chars import FrameTransform
from citeproof.extract.pdf.layout import (
    CAPTION_RE,
    PAGE_NUMBER_RE,
    Gutter,
    analyze_layout,
    find_gutter,
    is_table_row,
    layout_page,
    xy_bands,
)
from citeproof.extract.pdf.words import Word
from tests.unit.pdf_layout.helpers import PAGE_H, PAGE_W, Glyph, raw_page, raw_pdf, text_glyphs, word

LEFT_X = 7200
RIGHT_X = 31600
LEADING = 1200


def _column_words(prefix: str, x0: int, first_baseline: int, rows: int, start_index: int) -> list[Word]:
    out = []
    for r in range(rows):
        b = first_baseline + r * LEADING
        for k in range(4):
            out.append(word(f"{prefix}{r}w{k}", x0 + k * 5500, b, index=start_index + r * 4 + k))
    return out


def _two_column_words(rows: int = 10, top: int = 10000) -> list[Word]:
    return _column_words("L", LEFT_X, top, rows, 0) + _column_words("R", RIGHT_X, top, rows, 1000)


def _layout(words: Sequence[Word], number: int = 1) -> list[str]:
    tf = FrameTransform(0, PAGE_W, PAGE_H)
    pl = layout_page(number, None, PAGE_W, PAGE_H, tf, words)
    return [ln.text for ln in pl.lines]


# -- gutter --------------------------------------------------------------------------------------


def test_gutter_found_between_two_columns() -> None:
    g = find_gutter(_two_column_words(), PAGE_W)
    assert g is not None
    right_edge_of_left = LEFT_X + 3 * 5500 + len("L0w3") * 500
    assert right_edge_of_left <= g.x0 < g.x1 <= RIGHT_X
    assert g.run_x0 <= g.x0 and g.x1 <= g.run_x1
    assert g.column_at(LEFT_X) == 0 and g.column_at(RIGHT_X) == 1


def test_no_gutter_on_single_column_text() -> None:
    ws = []
    for r in range(12):
        x = 7200
        for k in range(9):
            text = "w" * (2 + (r * 7 + k * 3) % 6)  # ragged word lengths, as in running text
            ws.append(word(text, x, 10000 + r * LEADING, index=r * 9 + k))
            x += len(text) * 500 + 300
    assert find_gutter(ws, PAGE_W) is None


def test_no_gutter_with_too_few_rows() -> None:
    # 3 rows per side: a short table, not columns (docs/research/08 section 2.3)
    assert find_gutter(_two_column_words(rows=3), PAGE_W) is None


def test_no_gutter_without_vertical_overlap() -> None:
    ws = _column_words("L", LEFT_X, 10000, 8, 0) + _column_words("R", RIGHT_X, 40000, 8, 1000)
    assert find_gutter(ws, PAGE_W) is None


def test_gutter_shrinks_to_least_covered_run() -> None:
    # entry-start words of the right column poke into the whitespace (hanging indent)
    ws = _two_column_words(rows=12)
    ws += [word("[1]", RIGHT_X - 1100, 10000 + r * LEADING, index=5000 + r) for r in range(0, 12, 3)]
    g = find_gutter(ws, PAGE_W)
    assert g is not None
    assert g.x1 <= RIGHT_X - 1100


def test_gutter_geometry_helpers() -> None:
    g = Gutter(30000, 31000, 29000, 32000)
    assert g.crossed_by(29000, 32000, 100)
    assert not g.crossed_by(29000, 30400, 100)
    assert g.column_of(10000, 20000) == 0 and g.column_of(40000, 50000) == 1
    assert g.agrees_with(Gutter(30600, 31400, 30600, 31400), 400)
    assert g.agrees_with(Gutter(31500, 31900, 31500, 33000), 400)  # shared whitespace
    assert not g.agrees_with(Gutter(40000, 41000, 40000, 41000), 400)


# -- bands and order -----------------------------------------------------------------------------


def test_xy_bands_cut_on_full_width_whitespace() -> None:
    ws = [word("a", 0, 1000), word("b", 0, 2200, index=1), word("c", 0, 4000, index=2)]
    assert [[w.text for w in b] for b in xy_bands(ws)] == [["a", "b"], ["c"]]


def test_two_columns_read_left_then_right() -> None:
    texts = _layout(_two_column_words(rows=8))
    left = [t for t in texts if t.startswith("L")]
    assert texts[: len(left)] == left
    assert texts[0].startswith("L0w0") and texts[len(left)].startswith("R0w0")


def test_title_band_above_columns_comes_first() -> None:
    title = [word("Title", 25000, 5000, size=1700, index=9000)]
    texts = _layout(title + _two_column_words(rows=8))
    assert texts[0] == "Title"
    assert texts[1].startswith("L0")


def test_bands_with_aligned_whitespace_are_merged() -> None:
    # both columns have a blank strip at the same height: XY-cut splits the page into two
    # bands, which share the gutter and are merged back, so the left column is read whole
    upper = _column_words("L", LEFT_X, 10000, 7, 0) + _column_words("R", RIGHT_X, 10000, 7, 1000)
    lower = _column_words("M", LEFT_X, 20000, 7, 2000) + _column_words("S", RIGHT_X, 20000, 7, 3000)
    tf = FrameTransform(0, PAGE_W, PAGE_H)
    pl = layout_page(1, None, PAGE_W, PAGE_H, tf, upper + lower)
    assert len(pl.bands) == 1
    order = [t[0] for t in (ln.text for ln in pl.lines)]
    assert order == ["L"] * 7 + ["M"] * 7 + ["R"] * 7 + ["S"] * 7
    assert pl.reasons == ()


def test_spanning_row_inside_columns_is_uncertain() -> None:
    # a full-width row in the middle of the column flow, at the normal leading (one band)
    ws = [w for w in _two_column_words(rows=10) if w.baseline != 10000 + 4 * LEADING]
    ws += [word("spanning-object-across-the-gutter", 20000, 10000 + 4 * LEADING, index=8000)]
    tf = FrameTransform(0, PAGE_W, PAGE_H)
    pl = layout_page(1, None, PAGE_W, PAGE_H, tf, ws)
    assert len(pl.bands) == 1
    assert "column_order_uncertain" in pl.reasons
    assert all("column_order_uncertain" in ln.reasons for ln in pl.lines)
    span = [ln for ln in pl.lines if ln.column == -1]
    assert [ln.text for ln in span] == ["spanning-object-across-the-gutter"]
    # the spanning line cuts the band: upper segment (left, right), the line, lower segment
    texts = [ln.text[:2] for ln in pl.lines]
    assert texts[:8] == ["L0", "L1", "L2", "L3", "R0", "R1", "R2", "R3"]
    assert texts[8] == "sp"


def test_full_width_band_between_column_bands_keeps_page_order() -> None:
    upper = _column_words("L", LEFT_X, 10000, 8, 0) + _column_words("R", RIGHT_X, 10000, 8, 1000)
    middle = [word("a-full-width-paragraph-between-two-column-blocks", 15000, 22000, index=5000)]
    lower = _column_words("M", LEFT_X, 26000, 8, 2000) + _column_words("S", RIGHT_X, 26000, 8, 3000)
    tf = FrameTransform(0, PAGE_W, PAGE_H)
    pl = layout_page(1, None, PAGE_W, PAGE_H, tf, upper + middle + lower)
    assert len(pl.bands) == 3 and pl.bands[1].gutter is None
    # without a float caption or table rows this is ordinary page structure: no uncertainty
    assert pl.reasons == ()
    order = [ln.text[0] for ln in pl.lines]
    assert order == ["L"] * 8 + ["R"] * 8 + ["a"] + ["M"] * 8 + ["S"] * 8


def test_whole_row_crossing_the_gutter_is_one_spanning_line() -> None:
    ws = _two_column_words(rows=10)
    bottom = 10000 + 10 * LEADING
    ws += [
        word("A", 15000, bottom, index=8000),
        word("caption-crossing-the-gutter", 21000, bottom, index=8001),
    ]
    ws += [word("tail", 40000, bottom, index=8002)]
    texts = _layout(ws)
    assert texts[-1] == "A caption-crossing-the-gutter tail"


def test_row_with_word_gaps_on_the_gutter_still_spans() -> None:
    # a caption whose word gaps happen to fall on the centre line
    ws = _two_column_words(rows=10)
    bottom = 10000 + 10 * LEADING
    g = find_gutter(ws, PAGE_W)
    assert g is not None
    mid = g.center2 // 2
    ws += [
        word("Figure", mid - 3150, bottom, index=8000),
        word("two-reaching-into-the-right-column", mid + 150, bottom, index=8001),
    ]
    texts = _layout(ws)
    assert texts[-1] == "Figure two-reaching-into-the-right-column"


# -- headers and footers ---------------------------------------------------------------------------


def _page_glyphs(number: int, header: str | None, body_rows: int = 30) -> list[Glyph]:
    g: list[Glyph] = []
    if header is not None:
        g += text_glyphs(header, 7200, 4000)
    for r in range(body_rows):
        words = ("alpha", "beta", "gamma", "delta", "epsilon")
        g += text_glyphs(
            f"{words[(r + number) % 5]} body text {'x' * (r % 7)} lorem ipsum", 7200, 10000 + r * LEADING
        )
    g += text_glyphs(str(number), 30000, 75000)
    return g


def test_page_numbers_and_running_headers_are_removed() -> None:
    pages = [raw_page(_page_glyphs(n, "Journal of Tests, vol. 3"), number=n) for n in range(1, 5)]
    d = analyze_layout(raw_pdf(pages))
    for p in d.pages:
        assert {ln.text for ln in p.removed} == {"Journal of Tests, vol. 3", str(p.number)}
        assert "body text" in p.lines[0].text and "body text" in p.lines[-1].text
    assert all("Journal" not in ln.text for ln in d.lines)
    assert [ln.order for ln in d.lines] == list(range(len(d.lines)))


def test_header_repeated_on_too_few_pages_is_kept() -> None:
    pages = [raw_page(_page_glyphs(1, "Only once"), number=1), raw_page(_page_glyphs(2, None), number=2)]
    d = analyze_layout(raw_pdf(pages))
    assert d.lines[0].text == "Only once"


def test_number_only_line_in_body_is_kept() -> None:
    g = text_glyphs("intro text", 7200, 10000) + text_glyphs("1997", 7200, 11200)
    g += text_glyphs("more body text here", 7200, 12400) + text_glyphs("last body line", 7200, 40000)
    d = analyze_layout(raw_pdf([raw_page(g)]))
    assert "1997" in [ln.text for ln in d.lines]


def test_page_number_pattern() -> None:
    for s in ("7", "xii", "Page 3", "page 3 of 12", "- 4 -", "\u2013 12 \u2013"):
        assert PAGE_NUMBER_RE.fullmatch(s), s
    for s in ("7.", "[7]", "Section 3", "2015a"):
        assert not PAGE_NUMBER_RE.fullmatch(s), s


# -- floats ----------------------------------------------------------------------------------------


def _two_col_glyph_page(number: int, top: int = 10000, rows: int = 25) -> list[Glyph]:
    g: list[Glyph] = []
    for r in range(rows):
        b = top + r * LEADING
        g += text_glyphs(f"left {number} {r} text", LEFT_X, b)
        g += text_glyphs(f"right {number} {r} text", RIGHT_X, b)
    return g


def test_full_width_float_on_a_column_page_is_uncertain() -> None:
    p1 = _two_col_glyph_page(1)
    float_rows = text_glyphs("Baseline 0.91 0.88 0.89 412 37 1.9 0.93 0.90 0.91 398", 12000, 8000)
    caption = text_glyphs("Table 1: A full-width table across both columns of the page", 12000, 10500)
    p2 = float_rows + caption + _two_col_glyph_page(2, top=13000, rows=20)
    d = analyze_layout(raw_pdf([raw_page(p1, number=1), raw_page(p2, number=2)]))
    assert d.multi_column and d.document_gutter is not None
    page2 = d.pages[1]
    flagged = [ln for ln in page2.lines if ln.full_width_block]
    assert [ln.text for ln in flagged] == [
        "Baseline 0.91 0.88 0.89 412 37 1.9 0.93 0.90 0.91 398",
        "Table 1: A full-width table across both columns of the page",
    ]
    assert all(ln.reasons == ("column_order_uncertain",) for ln in flagged)
    assert all(not ln.full_width_block and ln.reasons == () for ln in page2.lines if ln not in flagged)
    assert page2.reasons == ("column_order_uncertain",)
    assert d.reasons == ("column_order_uncertain",)
    assert d.pages[0].reasons == ()


def test_title_block_on_first_page_is_not_a_float() -> None:
    title = text_glyphs("Table 1: a title that looks like a caption but heads page one", 12000, 6000)
    d = analyze_layout(raw_pdf([raw_page(title + _two_col_glyph_page(1, top=9000), number=1)]))
    assert d.multi_column
    assert not any(ln.full_width_block for ln in d.lines)
    assert d.reasons == ()


def test_full_width_text_without_float_marks_is_not_flagged() -> None:
    p1 = _two_col_glyph_page(1)
    p2 = text_glyphs("A single-column closing paragraph that runs across the full page width", 7200, 8000)
    d = analyze_layout(raw_pdf([raw_page(p1, number=1), raw_page(p2, number=2)]))
    assert not any(ln.full_width_block for ln in d.lines)


def test_caption_and_table_row_patterns() -> None:
    for s in ("Table 1: x", "Fig. 2. y", "Figure 10: z", "Algorithm 3. w", "TABLE IV: v"):
        assert CAPTION_RE.match(s) or s.startswith("TABLE"), s
    assert not CAPTION_RE.match("Tables of contents")
    assert is_table_row("Baseline A 0.91 0.88 0.89 412 37 1.9")
    assert not is_table_row("Computation 9 (8) (1997) 1735-1780.")
    assert not is_table_row("2(8):e124, 2005.")
    assert not is_table_row("")


# -- document --------------------------------------------------------------------------------------


def test_locate_maps_points_to_reading_positions() -> None:
    g = _two_col_glyph_page(1)
    d = analyze_layout(raw_pdf([raw_page(g)]))
    first_right = next(ln for ln in d.lines if ln.text.startswith("right 1 0 "))
    first_left = next(ln for ln in d.lines if ln.text.startswith("left 1 0 "))
    assert d.locate(1, RIGHT_X, 8000) == first_right.order
    assert d.locate(1, LEFT_X, 8000) == first_left.order
    assert d.locate(1, RIGHT_X, 70000) is None
    assert d.locate(9, 0, 0) is None
    assert d.column_at(1, RIGHT_X, 12000) == 1
    assert d.column_at(1, LEFT_X, 12000) == 0
    assert d.column_at(9, 0, 0) == -1


def test_empty_document() -> None:
    d = analyze_layout(raw_pdf([raw_page([], number=1)]))
    assert d.lines == () and not d.multi_column and d.pages[0].columns == 0


@settings(max_examples=40, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.text(alphabet="abc1[]", min_size=1, max_size=6),
            st.integers(min_value=0, max_value=55000),
            st.integers(min_value=2000, max_value=77000),
        ),
        max_size=60,
    )
)
def test_layout_keeps_every_word_once_and_is_deterministic(spec: list[tuple[str, int, int]]) -> None:
    g: list[Glyph] = []
    for t, x, b in spec:
        g += text_glyphs(t, x, b)
    pdf = raw_pdf([raw_page(g)])
    a = analyze_layout(pdf)
    assert a == analyze_layout(pdf)
    words_in_lines = sum(len(ln.words) for ln in a.lines) + sum(len(ln.words) for ln in a.pages[0].removed)
    from citeproof.extract.pdf.chars import normalize_page
    from citeproof.extract.pdf.words import build_words

    assert words_in_lines == len(build_words(normalize_page(pdf.pages[0])).words)
    assert [ln.order for ln in a.lines] == list(range(len(a.lines)))


# -- bare numbers at the foot of a page and page-number gutters --------------------------------------


def _numbered_page(number: int, foot: str | None) -> list[Glyph]:
    g = text_glyphs(str(number), 30000, 4000)  # the page number, in the top margin band
    words = ("alpha", "beta", "gamma", "delta", "epsilon")
    for r in range(30):
        g += text_glyphs(
            f"{words[(r + number) % 5]} entry text {'x' * (r % 7)} lorem ipsum", 7200, 10000 + r * LEADING
        )
    if foot is not None:
        g += text_glyphs(foot, 7200, 10000 + 30 * LEADING)  # last line, above the margin band
    return g


def test_a_number_ending_a_column_is_not_a_page_number() -> None:
    # glossa-27783 page 28: the DOI 10.1212/WNL.57.11.2045 broke before "2045", the last line
    # of the page; it was removed as a page number, being a bare number at the page foot
    pages = [raw_page(_numbered_page(n, "2045" if n == 2 else None), number=n) for n in range(1, 5)]
    d = analyze_layout(raw_pdf(pages))
    for p in d.pages:
        assert {ln.text for ln in p.removed} == {str(p.number)}
    assert "2045" in [ln.text for ln in d.page(2).lines]  # type: ignore[union-attr]


def _plain_page(number: int, foot: str | None) -> list[Glyph]:
    g: list[Glyph] = []
    words = ("alpha", "beta", "gamma", "delta", "epsilon")
    for r in range(30):
        g += text_glyphs(
            f"{words[(r + number) % 5]} entry text {'x' * (r % 7)} lorem ipsum", 7200, 10000 + r * LEADING
        )
    if foot is not None:
        g += text_glyphs(foot, 30000, 10000 + 31 * LEADING)  # outermost line, above the margin band
    return g


def test_page_numbers_on_two_pages_in_step_are_page_numbers() -> None:
    # elsarticle_num: the title page has no number and pages 2 and 3 print "2" and "3" above the
    # margin band; they were read into the last reference ("doi:10.1093/comjnl/27.2.97.3")
    pages = [raw_page(_plain_page(n, None if n == 1 else str(n)), number=n) for n in range(1, 4)]
    d = analyze_layout(raw_pdf(pages))
    assert [ln.text for ln in d.page(2).removed] == ["2"]  # type: ignore[union-attr]
    assert [ln.text for ln in d.page(3).removed] == ["3"]  # type: ignore[union-attr]
    # a lone outermost number out of step stays text
    pages = [raw_page(_plain_page(n, "160018" if n == 2 else None), number=n) for n in range(1, 4)]
    d = analyze_layout(raw_pdf(pages))
    assert "160018" in [ln.text for ln in d.page(2).lines]  # type: ignore[union-attr]


def test_a_foot_number_that_follows_the_page_sequence_is_a_page_number() -> None:
    pages = [raw_page(_numbered_page(n, str(n + 100)), number=n) for n in range(1, 5)]
    d = analyze_layout(raw_pdf(pages))
    for p in d.pages:
        assert {ln.text for ln in p.removed} == {str(p.number), str(p.number + 100)}


def test_a_page_number_in_the_gutter_does_not_move_the_gutter() -> None:
    # gen-R-validation-006.ieeetran page 2: the page number "2", centred on the gutter, made
    # the strip between the right column's labels and its text the emptiest one
    ws = _two_column_words(rows=10)
    plain = find_gutter(ws, PAGE_W)
    assert plain is not None
    folio = word("2", (plain.x0 + plain.x1) // 2 - 250, 10000 + 12 * LEADING, index=9999)
    assert find_gutter([*ws, folio], PAGE_W) == plain


def test_a_short_band_takes_the_gutter_of_the_band_above() -> None:
    # gen-R-validation-006.ieeetran page 1: two-column rows below a band gap, too few for a
    # gutter of their own, were read across both columns as one line each
    top = _two_column_words(rows=10, top=10000)
    short = _column_words("l", LEFT_X, 10000 + 12 * LEADING, 2, 5000) + _column_words(
        "r", RIGHT_X, 10000 + 12 * LEADING, 2, 6000
    )
    wide = []
    for r in range(30):
        b = 10000 + 16 * LEADING + r * LEADING
        wide += [word(f"f{r}w{k}", LEFT_X + k * 4000, b, index=7000 + 20 * r + k) for k in range(12)]
    texts = _layout([*top, *short, *wide])
    assert not any(t.startswith("l") and " r" in t for t in texts)
    assert "l0w0 l0w1 l0w2 l0w3" in texts and "r1w0 r1w1 r1w2 r1w3" in texts


# -- short bands on column pages ---------------------------------------------------------------------


def test_short_right_column_on_the_last_page_is_read_as_a_column() -> None:
    # gen-R-dev-009.ieeetran page 3: the right column holds only the last two lines of the
    # list, too few for a gutter of their own; read across, "ap-" in the left column was
    # joined to "quelen,” Environmental ..." in the right one
    p1 = _two_col_glyph_page(1)
    p2: list[Glyph] = []
    for r in range(6):
        p2 += text_glyphs(f"left closing line {r} of entry", LEFT_X, 10000 + r * LEADING)
    for r in range(2):
        p2 += text_glyphs(f"right tail {r} of the list", RIGHT_X, 10000 + r * LEADING)
    d = analyze_layout(raw_pdf([raw_page(p1, number=1), raw_page(p2, number=2)]))
    assert d.multi_column
    page2 = d.pages[1]
    assert [ln.text for ln in page2.lines] == [
        *(f"left closing line {r} of entry" for r in range(6)),
        *(f"right tail {r} of the list" for r in range(2)),
    ]
    assert page2.reasons == ()


def test_table_band_does_not_take_the_document_gutter() -> None:
    # a table whose cells leave the gutter free stays one band without a gutter
    p1 = _two_col_glyph_page(1)
    rows = [f"Baseline {r} 0.91 0.88 0.89 412" for r in range(3)]
    p2: list[Glyph] = []
    for r, row in enumerate(rows):
        p2 += text_glyphs(row, LEFT_X, 10000 + r * LEADING)
        p2 += text_glyphs("37 1.9 0.93 0.90", RIGHT_X, 10000 + r * LEADING)
    d = analyze_layout(raw_pdf([raw_page(p1, number=1), raw_page(p2, number=2)]))
    assert all(b.gutter is None for b in d.pages[1].bands)
    assert [ln.text for ln in d.pages[1].lines] == [f"{row} 37 1.9 0.93 0.90" for row in rows]
