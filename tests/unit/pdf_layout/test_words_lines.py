"""Word building and baseline line building (superscripts, font-change rejoin, math lines)."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from citeproof.extract.pdf.chars import normalize_page
from citeproof.extract.pdf.lines import build_lines, dominant_size, is_math_font, line_sort_key
from citeproof.extract.pdf.words import WordConfig, build_words, word_sort_key
from tests.unit.pdf_layout.helpers import Glyph, raw_page, text_glyphs, word

ITALIC = "ABCDEF+SFTI1000"


def _words(glyphs: list[Glyph], cfg: WordConfig | None = None) -> list[str]:
    page = normalize_page(raw_page(glyphs))
    wp = build_words(page, cfg) if cfg is not None else build_words(page)
    return [w.text for w in wp.words]


# -- words ---------------------------------------------------------------------------------------


def test_words_split_on_gaps() -> None:
    assert _words(text_glyphs("deep residual learning", 0, 1000)) == ["deep", "residual", "learning"]


def test_tight_gap_below_tolerance_does_not_split() -> None:
    # 1.4 pt gap at 10 pt: below 0.15 x size
    g = text_glyphs("ab", 0, 1000, space=0) + text_glyphs("cd", 1140, 1000)
    assert _words(g) == ["abcd"]


def test_gap_above_tolerance_splits() -> None:
    g = text_glyphs("ab", 0, 1000) + text_glyphs("cd", 1160, 1000)
    assert _words(g) == ["ab", "cd"]


def test_tolerance_is_configurable() -> None:
    g = text_glyphs("ab", 0, 1000) + text_glyphs("cd", 1160, 1000)
    assert _words(g, WordConfig(x_tolerance_pct=20)) == ["abcd"]


def test_font_change_splits_word() -> None:
    g = text_glyphs("Proceedings", 0, 1000, font=ITALIC) + text_glyphs(",", 5500, 1000)
    assert _words(g) == ["Proceedings", ","]


def test_space_glyph_separates() -> None:
    g = [Glyph("a", 0, 1000), Glyph(" ", 500, 1000), Glyph("b", 600, 1000)]
    assert _words(g) == ["a", "b"]


def test_non_upright_glyphs_are_set_aside_and_counted() -> None:
    g = [*text_glyphs("text", 0, 1000), Glyph("x", 50000, 5000, upright=False)]
    wp = build_words(normalize_page(raw_page(g)))
    assert [w.text for w in wp.words] == ["text"]
    assert wp.non_upright_chars == 1


def test_words_use_geometry_not_stream_order() -> None:
    g = text_glyphs("second", 0, 3000) + text_glyphs("first", 0, 1000)
    assert _words(g) == ["first", "second"]


def test_word_baseline_ignores_a_lowered_glyph() -> None:
    # the TeX logo: T, a lowered E, X
    g = [Glyph("T", 0, 1000), Glyph("E", 450, 1215), Glyph("X", 900, 1000)]
    wp = build_words(normalize_page(raw_page(g)))
    (w,) = wp.words
    assert w.text == "TEX"
    assert w.baseline == 1000 and w.bottom == 1215


def test_word_sort_key_is_total() -> None:
    g = text_glyphs("a b c", 0, 1000) + text_glyphs("d e", 0, 2500)
    wp = build_words(normalize_page(raw_page(g)))
    keys = [word_sort_key(w) for w in wp.words]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)


@given(
    st.lists(
        st.tuples(
            st.sampled_from(["a", "b", " ", "1", "-"]),
            st.integers(min_value=0, max_value=3000),
            st.integers(min_value=1000, max_value=3000),
        ),
        max_size=40,
    )
)
def test_every_ink_glyph_lands_in_exactly_one_word(spec: list[tuple[str, int, int]]) -> None:
    glyphs = [Glyph(t, x, b) for t, x, b in spec]
    page = normalize_page(raw_page(glyphs))
    wp = build_words(page)
    ink = [c for c in page.chars if not c.is_space]
    assert sum(w.char_count for w in wp.words) == len(ink)
    assert "".join(sorted("".join(w.text for w in wp.words))) == "".join(sorted(c.text for c in ink))
    assert build_words(page) == wp


# -- lines ---------------------------------------------------------------------------------------


def test_lines_cluster_by_baseline() -> None:
    ws = [word("one", 0, 1000, index=0), word("two", 2000, 1150, index=1), word("three", 0, 2400, index=2)]
    lines = build_lines(ws, page=1, column=0)
    assert [ln.text for ln in lines] == ["one two", "three"]
    assert [ln.column for ln in lines] == [0, 0]
    keys = [line_sort_key(ln) for ln in lines]
    assert keys == sorted(keys)


def test_superscript_is_tagged_and_glued() -> None:
    ws = [
        word("work", 0, 1000, index=0),
        word("1\u20134", 2000, 650, size=700, index=1),
        word("has", 3500, 1000, index=2),
    ]
    (ln,) = build_lines(ws, page=1, column=0)
    assert ln.text == "work^{1\u20134} has"
    assert ln.superscripts == ("1\u20134",)
    assert ln.size == 1000
    start, end = ln.word_spans[1]
    assert ln.text[start:end] == "1\u20134"


def test_adjacent_superscript_words_form_one_group() -> None:
    ws = [
        word("claim.", 0, 1000, index=0),
        word("1", 3000, 650, size=700, index=1),
        word(",", 3350, 650, size=700, font="ABCDEF+SFRM0700", index=2),
        word("2", 3700, 650, size=700, index=3),
    ]
    (ln,) = build_lines(ws, page=1, column=0)
    assert ln.text == "claim.^{1,2}"
    assert ln.superscripts == ("1,2",)


def test_small_text_without_host_line_forms_its_own_line() -> None:
    ws = [
        word("body", 0, 1000, index=0),
        word("text", 2500, 1000, index=1),
        word("footnote", 0, 5000, size=800, index=2),
    ]
    lines = build_lines(ws, page=1, column=0)
    assert [ln.text for ln in lines] == ["body text", "footnote"]
    assert lines[1].superscripts == () and lines[1].size == 800


def test_small_word_on_the_baseline_is_not_a_superscript() -> None:
    ws = [word("Name", 0, 1000, index=0), word("SMALLCAPS", 2200, 1000, size=800, index=1)]
    (ln,) = build_lines(ws, page=1, column=0)
    assert ln.superscripts == ()
    assert ln.text == "Name SMALLCAPS"


def test_font_change_pieces_are_rejoined() -> None:
    ws = [word("Proceedings", 0, 1000, font="ABCDEF+SFTI1000", index=0), word(",", 5500, 1000, index=1)]
    (ln,) = build_lines(ws, page=1, column=0)
    assert ln.text == "Proceedings,"
    assert ln.font == "ABCDEF+SFTI1000"


def test_overlapping_boxes_of_different_fonts_share_a_line() -> None:
    cjk = word("\u738b", 2000, 1250, font="ABCDEF+gbsnu73", index=1)
    ws = [word("and", 0, 1000, index=0), cjk]
    assert [ln.text for ln in build_lines(ws, page=1, column=0)] == ["and \u738b"]


def test_math_lines_are_flagged() -> None:
    assert is_math_font("ABCDEF+CMMI10") and is_math_font("CMSY7") and is_math_font("XYZABC+STIXMath")
    assert not is_math_font("ABCDEF+CMR10") and not is_math_font("NimbusRomNo9L-Regu")
    ws = [word("xyz", 0, 1000, font="ABCDEF+CMMI10", index=0), word("=", 2000, 1000, index=1)]
    (ln,) = build_lines(ws, page=1, column=0)
    assert ln.math


def test_dominant_size_weights_glyphs_and_breaks_ties_upwards() -> None:
    assert dominant_size([word("aaaa", 0, 1000, size=900), word("bb", 0, 2000, size=1000)]) == 900
    assert dominant_size([word("aa", 0, 1000, size=900), word("bb", 0, 2000, size=1000)]) == 1000


def test_line_style_signature() -> None:
    (ln,) = build_lines([word("References", 0, 1000, size=1435, font="ABCDEF+SFBX1440")], 1, 0)
    assert ln.style == ("SFBX1440", 144)
    assert ln.with_reasons("column_order_uncertain").reasons == ("column_order_uncertain",)
