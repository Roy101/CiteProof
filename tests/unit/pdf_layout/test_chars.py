"""Glyph normalization: accents, ligatures, unmapped glyphs, rotated pages."""

from __future__ import annotations

import unicodedata

import pytest
from hypothesis import given
from hypothesis import strategies as st

from citeproof.extract.pdf.chars import (
    LIGATURES,
    REPLACEMENT_CHARACTER,
    SPACING_ACCENTS,
    FrameTransform,
    Rect,
    expand_ligatures,
    font_base_name,
    normalize_chars,
    normalize_page,
)
from tests.unit.pdf_layout.helpers import ADVANCE, Glyph, raw_page, raw_pdf, text_glyphs

CM = "NWKSAS+CMR10"


def _texts(glyphs: list[Glyph]) -> list[str]:
    return [c.text for c in normalize_page(raw_page(glyphs)).chars]


def test_font_base_name_strips_subset_prefix_only() -> None:
    assert font_base_name("ABCDEF+CMR10") == "CMR10"
    assert font_base_name("CMR10") == "CMR10"
    assert font_base_name("abcdef+CMR10") == "abcdef+CMR10"
    assert font_base_name("ABC+CMR10") == "ABC+CMR10"


def test_spacing_accent_before_base_is_composed() -> None:
    # OT1 "M\"uller": the diaeresis is drawn over the u as its own glyph
    g = [
        Glyph("M", 0, 1000, font=CM),
        Glyph("\u00a8", 500, 1000, font=CM),
        Glyph("u", 500, 1000, font=CM),
        Glyph("l", 1000, 1000, font=CM),
    ]
    page = normalize_page(raw_page(g))
    assert [c.text for c in page.chars] == ["M", "\u00fc", "l"]
    assert page.accents_composed == 1
    composed = page.chars[1]
    assert composed.index == 2  # the base glyph keeps its stream index
    assert unicodedata.is_normalized("NFC", composed.text)


def test_accent_after_base_is_composed() -> None:
    g = [Glyph("e", 0, 1000), Glyph("\u00b4", 0, 1000), Glyph("t", 500, 1000)]
    assert _texts(g) == ["\u00e9", "t"]


def test_dotless_i_takes_the_accent() -> None:
    # "Garc\\'{\\i}a" in OT1: acute accent over a dotless i
    g = [Glyph("c", 0, 1000), Glyph("\u00b4", 500, 1000), Glyph("\u0131", 520, 1000, width=300)]
    assert _texts(g) == ["c", "\u00ed"]


def test_nested_accents_apply_innermost_first() -> None:
    # "Nguy\\~{\\^e}n": the outer tilde is drawn first and beside the letter, then the
    # circumflex over the e (positions from the apalike fixture)
    g = [
        Glyph("y", 41450, 1000, width=575),
        Glyph("\u02dc", 42025, 1000, width=546),
        Glyph("\u02c6", 42540, 1000, width=546),
        Glyph("e", 42571, 1000, width=485),
        Glyph("n", 43056, 1000, width=606),
    ]
    page = normalize_page(raw_page(g))
    assert [c.text for c in page.chars] == ["y", "\u1ec5", "n"]
    # the composed glyph covers the tilde's advance, so no gap opens inside the word
    assert page.chars[1].x0 == 42025
    assert page.chars[0].x1 == page.chars[1].x0


def test_accent_without_overlap_stays() -> None:
    g = [Glyph("a", 0, 1000), Glyph("\u00a8", 5000, 1000)]
    assert _texts(g) == ["a", "\u00a8"]


def test_accent_on_other_line_stays() -> None:
    g = [Glyph("a", 0, 1000), Glyph("\u00b4", 0, 3000)]
    assert _texts(g) == ["a", "\u00b4"]


def test_accent_needs_letter_base() -> None:
    g = [Glyph("1", 0, 1000), Glyph("\u00a8", 0, 1000)]
    assert _texts(g) == ["1", "\u00a8"]


def test_ot1_stroke_builds_l_with_stroke() -> None:
    g = [Glyph("(cid:32)", 100, 1000, font=CM, width=300), Glyph("L", 0, 1000, font=CM)]
    page = normalize_page(raw_page(g))
    assert [c.text for c in page.chars] == ["\u0141"]
    assert page.cid_unmapped == 0
    assert page.diagnostics == ()


def test_ot1_stroke_outside_computer_modern_is_unmapped() -> None:
    g = [Glyph("(cid:32)", 100, 1000, font="ABCDEF+Times-Roman", width=300), Glyph("L", 0, 1000)]
    page = normalize_page(raw_page(g))
    assert [c.text for c in page.chars] == [REPLACEMENT_CHARACTER, "L"]
    assert page.chars[0].reasons == ("cid_glyph_unmapped",)


def test_cid_glyph_becomes_replacement_character_with_diagnostic() -> None:
    g = [Glyph("a", 0, 1000), Glyph("(cid:7)", 500, 1000), Glyph("(cid:8)", 1000, 1000)]
    page = normalize_page(raw_page(g, number=3, label="iii"))
    assert [c.text for c in page.chars] == ["a", REPLACEMENT_CHARACTER, REPLACEMENT_CHARACTER]
    assert page.chars[1].reasons == ("cid_glyph_unmapped",)
    assert page.cid_unmapped == 2
    (d,) = page.diagnostics
    assert d.code == "pdf.cid_glyph_unmapped"
    assert d.args == {"count": "2", "page": "3"}
    assert d.location is not None and d.location.pdf_page == 3 and d.location.page_label == "iii"


@pytest.mark.parametrize(("lig", "letters"), sorted(LIGATURES.items()))
def test_ligatures_expand(lig: str, letters: str) -> None:
    assert _texts([Glyph(lig, 0, 1000)]) == [letters]


def test_multi_letter_glyph_text_is_kept() -> None:
    assert _texts([Glyph("fi", 0, 1000)]) == ["fi"]


def test_presentation_form_without_decomposition_is_flagged() -> None:
    # U+FB07..U+FB12 are unassigned; NFKC leaves them unchanged
    text, unmapped = expand_ligatures("\ufb07")
    assert unmapped and text == "\ufb07"
    page = normalize_page(raw_page([Glyph("\ufb07", 0, 1000)]))
    assert page.chars[0].reasons == ("ligature_unmapped",)


def test_armenian_ligature_decomposes() -> None:
    text, unmapped = expand_ligatures("\ufb13")
    assert not unmapped and text == unicodedata.normalize("NFKC", "\ufb13")


def test_text_is_nfc() -> None:
    page = normalize_page(raw_page([Glyph("e\u0301", 0, 1000)]))
    assert page.chars[0].text == "\u00e9"


def test_outside_page_box_reason_is_carried() -> None:
    g = Glyph("a", -500, 1000)
    rp = raw_page([g])
    rc = rp.chars[0].model_copy(update={"reasons": ("outside_page_box",)})
    page = normalize_page(rp.model_copy(update={"chars": (rc,)}))
    assert page.chars[0].reasons == ("outside_page_box",)
    assert page.chars[0].x0 == -500


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_frame_transform_round_trip(rotation: int) -> None:
    tf = FrameTransform(rotation, 61200, 79200)
    pts = [(0, 0), (61200, 79200), (100, 7000), (61199, 1)]
    mapped = [tf.point(x, y) for x, y in pts]
    for tx, ty in mapped:
        assert 0 <= tx <= tf.text_width and 0 <= ty <= tf.text_height
    assert len(set(mapped)) == len(pts)
    r = tf.rect(Rect(10, 20, 30, 50))
    assert r.x0 <= r.x1 and r.top <= r.bottom
    assert (r.x1 - r.x0, r.bottom - r.top) in ((20, 30), (30, 20))


def test_frame_transform_identity_and_dimensions() -> None:
    tf = FrameTransform(0, 100, 200)
    assert tf.point(3, 4) == (3, 4)
    assert (tf.text_width, tf.text_height) == (100, 200)
    tf90 = FrameTransform(90, 100, 200)
    assert (tf90.text_width, tf90.text_height) == (200, 100)


def _rotated_line(text: str, line_x: int) -> list[Glyph]:
    """Glyphs of a /Rotate 90 page: a text line runs top to bottom at x = line_x."""
    out = []
    y = 1000
    for ch in text:
        out.append(Glyph(ch, line_x, y + ADVANCE, width=1000, upright=False))
        y += ADVANCE
    return out


def test_rotated_page_is_turned_back() -> None:
    # visible frame 792 x 612 (landscape after /Rotate 90); text lines run downwards
    glyphs = _rotated_line("ab", 70000) + _rotated_line("cd", 68000)
    rp = raw_page(glyphs, width=79200, height=61200, rotation=90)
    page = normalize_page(rp)
    assert page.rotation == 90
    assert (page.width, page.height) == (61200, 79200)
    assert all(c.upright for c in page.chars)
    by_text = {c.text: c for c in page.chars}
    # left-to-right inside a line, and the right-most visible line is the first text line
    assert by_text["a"].x0 < by_text["b"].x0
    assert by_text["a"].top < by_text["c"].top
    # the font size is the glyph height in the text frame
    assert by_text["a"].size == 1000
    # regions stay in the visible frame
    assert by_text["a"].region == Rect(70000, 500, 71000, 1500)


def test_rotated_page_with_upright_text_is_left_alone() -> None:
    rp = raw_page(text_glyphs("abc", 0, 1000), width=79200, height=61200, rotation=90)
    page = normalize_page(rp)
    assert page.rotation == 0
    assert all(c.upright for c in page.chars)


def test_normalize_chars_covers_every_page() -> None:
    pdf = raw_pdf([raw_page(text_glyphs("a", 0, 1000), number=1), raw_page([], number=2)])
    pages = normalize_chars(pdf)
    assert [p.number for p in pages] == [1, 2]
    assert pages[1].chars == ()


@given(
    st.lists(
        st.tuples(
            st.sampled_from(["a", "e", "u", "i", "\u0131", "1", "(cid:3)", "\ufb01", *SPACING_ACCENTS]),
            st.integers(min_value=-2000, max_value=5000),
            st.sampled_from([1000, 1100, 4000]),
        ),
        max_size=30,
    )
)
def test_normalization_is_total_and_deterministic(spec: list[tuple[str, int, int]]) -> None:
    glyphs = [Glyph(t, x, b) for t, x, b in spec]
    rp = raw_page(glyphs)
    a = normalize_page(rp)
    b = normalize_page(rp)
    assert a == b
    assert len(a.chars) <= len(glyphs)
    assert [c.index for c in a.chars] == sorted(c.index for c in a.chars)
    for c in a.chars:
        assert c.text and unicodedata.is_normalized("NFC", c.text)
        assert "(cid:" not in c.text
        assert c.region.x0 <= c.region.x1 and c.region.top <= c.region.bottom
