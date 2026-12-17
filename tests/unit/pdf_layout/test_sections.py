"""Reference-section location: headings, end rules and the line filters."""

from __future__ import annotations

from dataclasses import replace

import pytest

from citeproof.extract.pdf.layout import DocumentLayout
from citeproof.extract.pdf.lines import Line, build_lines
from citeproof.extract.pdf.sections import (
    EndRule,
    ExclusionCause,
    find_reference_section,
    heading_text,
    is_reference_heading,
    locate_reference_section,
)
from tests.unit.pdf_layout.helpers import word

BODY = "ABCDEF+SFRM1095"
HEAD = "ABCDEF+SFBX1440"
MATH = "ABCDEF+CMMI10"


def _lines(spec: list[tuple[str, int, str]]) -> list[Line]:
    """One line per ``(text, size, font)`` entry, in reading order."""
    out: list[Line] = []
    for k, (text, size, font) in enumerate(spec):
        ws = []
        x = 7200
        for j, t in enumerate(text.split(" ")):
            ws.append(word(t, x, 10000 + 1500 * k, size=size, font=font, index=100 * k + j))
            x += len(t) * 500 * size // 1000 + 300
        (ln,) = build_lines(ws, page=1, column=0)
        out.append(replace(ln, order=k))
    return out


def _refs(n: int, size: int = 1095, font: str = BODY) -> list[tuple[str, int, str]]:
    out: list[tuple[str, int, str]] = []
    for i in range(1, n + 1):
        out.append((f"[{i}] Author {i}. A title of the work. Journal, 2020.", size, font))
        out.append(("continued text of the entry, pages 1-9.", size, font))
    return out


@pytest.mark.parametrize(
    "text",
    [
        "References",
        "REFERENCES",
        "7 References",
        "VII. References",
        "A. References",
        "Reference",
        "References cited",
        "Bibliography",
        "Literature Cited",
        "Works Cited",
        "Literaturverzeichnis",
        "Literatur",
        "R\u00e9f\u00e9rences",
        "R\u00e9f\u00e9rences bibliographiques",
        "Bibliographie",
        "Referencias",
        "Bibliograf\u00eda",
        "Riferimenti bibliografici",
        "Refer\u00eancias",
        "Refer\u00eancias bibliogr\u00e1ficas",
        "Literatuur",
        "\u0421\u043f\u0438\u0441\u043e\u043a \u043b\u0438\u0442\u0435\u0440\u0430\u0442\u0443\u0440\u044b",
        "\u041b\u0438\u0442\u0435\u0440\u0430\u0442\u0443\u0440\u0430",
        "\u53c2\u8003\u6587\u732e",
        "\ucc38\uace0\ubb38\ud5cc",
        "\u6587\u732e",
        "R E F E R E N C E S",
        "References:",
    ],
)
def test_heading_variants_match(text: str) -> None:
    assert is_reference_heading(text)


@pytest.mark.parametrize(
    "text",
    [
        "References to prior work are given below",
        "See the references",
        "[3] References",
        "Referee report",
        "",
    ],
)
def test_non_headings_do_not_match(text: str) -> None:
    assert not is_reference_heading(text)


def test_heading_text_normalizes() -> None:
    assert heading_text("  R E F E R E N C E S ") == "REFERENCES"
    assert heading_text("Refer\u00adences") != ""


def test_last_heading_wins() -> None:
    spec = [
        ("Contents", 1435, HEAD),
        ("References", 1095, BODY),  # table-of-contents entry
        ("1 Introduction", 1435, HEAD),
        ("Body text that cites [1].", 1095, BODY),
        ("References", 1435, HEAD),
        *_refs(3),
    ]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert sec.start == 4 and sec.heading.text == "References"
    assert sec.end_rule is EndRule.DOCUMENT_END and sec.end_line is None
    assert len(sec.lines) == 6 and sec.excluded == () and sec.reasons == ()
    assert sec.body_size == 1095
    assert sec.pages == (1,)


def test_end_by_heading_style() -> None:
    spec = [("References", 1435, HEAD), *_refs(2), ("A Proofs", 1435, HEAD), ("Appendix text.", 1095, BODY)]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert sec.end_rule is EndRule.HEADING_STYLE
    assert sec.end_line is not None and sec.end_line.text == "A Proofs"
    assert sec.end == 5 and len(sec.lines) == 4


def test_heading_style_rule_is_off_when_heading_looks_like_the_entries() -> None:
    # IEEE: a small-caps heading in the same font and size as the entries
    spec = [("REFERENCES", 797, BODY), *_refs(3, size=797)]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert sec.end_rule is EndRule.DOCUMENT_END and len(sec.lines) == 6


def test_author_continuation_line_does_not_end_an_ieee_section() -> None:
    # IEEE: the heading is in the entry font, and an entry wraps before "K. Schindler, ..."
    spec = [
        ("REFERENCES", 797, BODY),
        ("[1] B. Ke, A. Obukhov, S. Huang, N. Metzger, R. C. Daudt, and", 797, BODY),
        ("K. Schindler, Repurposing diffusion-based image generators for monoc-", 797, BODY),
        ("ular depth estimation, in Proc. CVPR, 2024, pp. 9492-9502.", 797, BODY),
        *_refs(3, size=797),
    ]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert sec.end_rule is EndRule.DOCUMENT_END and len(sec.lines) == 9


def test_lettered_appendix_heading_in_a_distinct_style_still_ends_the_section() -> None:
    spec = [("References", 1435, HEAD), *_refs(2), ("A. Proof of Lemma 1", 1435, HEAD)]
    lines = _lines(spec)
    lines[-1] = replace(lines[-1], size=1600)
    sec = find_reference_section(lines)
    assert sec is not None
    assert sec.end_rule is EndRule.APPENDIX_HEADING and len(sec.lines) == 4


def test_end_by_larger_font_is_uncertain() -> None:
    spec = [("References", 1200, HEAD), *_refs(2), ("Biography", 1700, "ABCDEF+SFRM1728")]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert sec.end_rule is EndRule.LARGER_FONT
    assert sec.reasons == ("section_end_uncertain",)


def test_end_by_appendix_heading_in_heading_font() -> None:
    spec = [("References", 1435, HEAD), *_refs(2), ("Appendix", 1435, HEAD)]
    lines = _lines(spec)
    # a larger size than the heading: the style rule does not fire, the appendix rule does
    lines[-1] = replace(lines[-1], size=1600)
    sec = find_reference_section(lines)
    assert sec is not None
    assert sec.end_rule is EndRule.APPENDIX_HEADING


def test_filters_exclude_other_sizes_captions_tables_and_math() -> None:
    spec = [
        ("References", 1435, HEAD),
        ("[1] Author. Title. Journal, 2020.", 1095, BODY),
        ("Table 2: Results of the experiment.", 1095, BODY),
        ("Baseline 0.91 0.88 0.89 412", 1095, BODY),
        ("x = y", 1095, MATH),
        ("a footnote in small print", 800, BODY),
        ("[2] Author. Title. Journal, 2021.", 1095, BODY),
        ("[3] Author. Title 2 (8) (1997) 1735 1780.", 1095, BODY),
    ]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert [ln.text[:3] for ln in sec.lines] == ["[1]", "[2]", "[3]"]
    causes = [e.cause for e in sec.excluded]
    assert causes == [
        ExclusionCause.CAPTION,
        ExclusionCause.TABLE_ROW,
        ExclusionCause.MATH_FONT,
        ExclusionCause.FONT_SIZE,
    ]
    assert sec.reasons == ("math_font_line_skipped",)


def test_full_width_block_lines_are_excluded_and_reasons_collected() -> None:
    lines = _lines([("References", 1435, HEAD), *_refs(2)])
    lines[2] = replace(lines[2].with_reasons("column_order_uncertain"), full_width_block=True)
    sec = find_reference_section(lines)
    assert sec is not None
    assert [e.cause for e in sec.excluded] == [ExclusionCause.FULL_WIDTH_BLOCK]
    assert sec.reasons == ("column_order_uncertain",)


def test_no_heading_means_no_section_and_a_diagnostic() -> None:
    lines = tuple(_lines([("Body only.", 1095, BODY), ("More body.", 1095, BODY)]))
    assert find_reference_section(lines) is None
    layout = DocumentLayout(pages=(), lines=lines, multi_column=False, document_gutter=None)
    res = locate_reference_section(layout)
    assert res.section is None
    assert [d.code for d in res.diagnostics] == ["pdf.no_reference_section"]


def test_heading_on_the_last_line_is_ignored() -> None:
    assert find_reference_section(_lines([("Body.", 1095, BODY), ("References", 1435, HEAD)])) is None


def test_math_line_is_never_a_heading() -> None:
    spec = [("References", 1435, HEAD), *_refs(1), ("References", 1095, MATH), ("tail", 1095, BODY)]
    sec = find_reference_section(_lines(spec))
    assert sec is not None and sec.start == 0


FIG = "ABCDEF+DejaVuSans"


def test_a_figure_label_after_the_list_is_not_the_heading() -> None:
    spec = [
        ("Body text that cites [1].", 1095, BODY),
        ("References", 1435, HEAD),
        *_refs(3),
        ("A Extra results", 1435, HEAD),
        ("Some appendix text describing the plot below.", 1095, BODY),
        ("Reference", 731, FIG),
        ("Ours", 731, FIG),
    ]
    lines = _lines(spec)
    sec = find_reference_section(lines)
    assert sec is not None and sec.heading is not None
    assert sec.start == 1 and len(sec.lines) == 6
    assert [ln.text for ln in sec.rejected] == ["Reference"]
    layout = DocumentLayout(pages=(), lines=tuple(lines), multi_column=False, document_gutter=None)
    res = locate_reference_section(layout)
    assert [d.code for d in res.diagnostics] == ["pdf.reference_heading_rejected"]
    assert res.diagnostics[0].args == {"text": "Reference", "page": "1"}


def test_a_heading_followed_by_nothing_reference_like_is_rejected() -> None:
    spec = [
        ("References", 1435, HEAD),
        *_refs(2),
        ("Reference", 1095, BODY),  # e.g. a table column header at body size
        ("Ours is better than the baseline here.", 1095, BODY),
    ]
    sec = find_reference_section(_lines(spec))
    assert sec is not None and sec.start == 0
    assert len(sec.rejected) == 1


def test_a_list_without_a_heading_is_found_by_its_markers() -> None:
    spec = [
        ("Body text that cites [1] and [2].", 1095, BODY),
        ("[1] is the classic reference here.", 1095, BODY),  # only one marker in sequence
        ("More body text.", 1095, BODY),
        ("reference", 731, FIG),  # a plot label
        ("more text", 1095, BODY),
        *_refs(4, size=900),
    ]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert sec.heading is None
    assert sec.start == 5 and len(sec.lines) == 8
    assert sec.reasons == ("reference_heading_missing",)
    assert [ln.text for ln in sec.rejected] == ["reference"]


def test_two_markers_are_not_a_headingless_list() -> None:
    spec = [("Body.", 1095, BODY), *_refs(2), ("tail", 1095, BODY)]
    assert find_reference_section(_lines(spec)) is None


def test_no_plausible_heading_reports_each_rejection() -> None:
    lines = tuple(_lines([("Body.", 1095, BODY), ("Reference", 731, FIG), ("Ours", 731, FIG)]))
    layout = DocumentLayout(pages=(), lines=lines, multi_column=False, document_gutter=None)
    res = locate_reference_section(layout)
    assert res.section is None
    assert [d.code for d in res.diagnostics] == ["pdf.reference_heading_rejected", "pdf.no_reference_section"]


def test_an_author_biography_after_the_list_ends_the_section() -> None:
    spec = [
        ("References", 1095, BODY),
        *_refs(3),
        ("Vijay Badrinarayanan obtained his Ph.D from INRIA Rennes, France.", 1095, BODY),
        ("He is currently a research fellow.", 1095, BODY),
    ]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert sec.end_rule is EndRule.BIOGRAPHY
    assert all("Badrinarayanan" not in ln.text for ln in sec.lines)


def test_a_biography_like_line_before_any_marker_does_not_end_the_section() -> None:
    spec = [("References", 1200, HEAD), ("Smith received the prize.", 1095, BODY), *_refs(2)]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert sec.end_rule is EndRule.DOCUMENT_END


def test_a_supplementary_heading_smaller_than_the_heading_ends_the_section() -> None:
    spec = [
        ("References", 1440, HEAD),
        *_refs(3),
        ("Supplementary Materials", 1200, "ABCDEF+SFBX1200"),
        ("Pseudocode description of the algorithm.", 1095, BODY),
    ]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert sec.end_rule is EndRule.APPENDIX_HEADING
    assert all("Pseudocode" not in ln.text for ln in sec.lines)


SIAM_R = "ABCDEF+CMR8"
SIAM_TI = "ABCDEF+CMTI8"
SIAM_SC = "ABCDEF+CMCSC10"


def test_a_heading_in_the_entries_own_font_does_not_end_the_list_at_a_short_line() -> None:
    # arxiv-2102.07263 (SIAM): "REFERENCES" is set in CMR8, which the entries also use for
    # whole continuation lines ("2020.", "A concrete example, SIAM Review, ...")
    spec = [("REFERENCES", 800, SIAM_R)]
    for i in range(1, 8):
        spec += [
            (f"[{i}] B. M. Adams et al., Dakota, a multilevel parallel object-oriented", 800, SIAM_SC),
            ("framework for design optimization, parameter estimation, uncertainty", 800, SIAM_TI),
            ("2020.", 800, SIAM_R),
            ("A concrete example, SIAM Review, 57 (2015), pp. 131-149.", 800, SIAM_R),
        ]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert sec.end_rule is EndRule.DOCUMENT_END
    assert sum(1 for ln in sec.lines if ln.text.startswith("[")) == 7


def test_a_lettered_heading_needs_a_capital_after_the_letter() -> None:
    # arxiv-2102.07263: "A concrete example, SIAM Review, ..." was read as an appendix heading
    # "A Xxx" (set a little smaller than the heading, in its font)
    spec = [
        ("References", 1440, HEAD),
        *_refs(3),
        ("A concrete example of a heading", 1431, HEAD),
        *_refs(1),
    ]
    sec = find_reference_section(_lines(spec))
    assert sec is not None and sec.end_rule is EndRule.DOCUMENT_END
    spec[-3] = ("A Concrete Appendix", 1431, HEAD)
    sec = find_reference_section(_lines(spec))
    assert sec is not None and sec.end_rule is EndRule.APPENDIX_HEADING


@pytest.mark.parametrize(
    "line",
    [
        # gen-R-dev-010.plainnat: a title line of entry [7]
        "CD49d is the strongest flow cytometry-based predictor of overall survival",
        "Deep Learning is the subject of this survey",
    ],
)
def test_title_lines_that_read_like_a_biography_do_not_end_the_section(line: str) -> None:
    spec = [("References", 1440, HEAD), *_refs(2), (line, 1095, BODY), *_refs(2)]
    sec = find_reference_section(_lines(spec))
    assert sec is not None
    assert sec.end_rule is EndRule.DOCUMENT_END


def test_a_biography_naming_a_position_ends_the_section() -> None:
    spec = [
        ("References", 1095, BODY),
        *_refs(3),
        ("Jane Q. Doe is an associate professor at the University of Tests.", 1095, BODY),
    ]
    sec = find_reference_section(_lines(spec))
    assert sec is not None and sec.end_rule is EndRule.BIOGRAPHY
