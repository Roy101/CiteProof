# ruff: noqa: RUF001
"""Citation patterns, anchors and self-check helpers, rule by rule."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from citeproof.extract.pdf.anchors import anchor_key
from citeproof.extract.pdf.citations import (
    BRACKET_RANGE_RE,
    NUMERIC_CITE_RE,
    PAREN_NUMERIC_RE,
    ReferenceInfo,
    author_year_pattern,
    equation_labels,
    expand_numbers,
    front_matter_end,
    line_marks,
    normalize_label,
)
from citeproof.extract.pdf.joiner import JoinDecision
from citeproof.extract.pdf.selfcheck import (
    check_anchor_count,
    check_dehyphenation,
    check_excluded,
    check_numbering,
    check_overlong,
    check_uncited,
    font_style,
    strip_backref,
    title_crosses_typeface,
)


@pytest.mark.parametrize(
    ("group", "expected"),
    [
        ("1", [1]),
        ("1, 2", [1, 2]),
        ("1–4", [1, 2, 3, 4]),
        ("1-3; 7", [1, 2, 3, 7]),
        ("2 — 3", [2, 3]),
        ("3–1", None),
        ("1–200", None),
        ("a", None),
        ("", None),
    ],
)
def test_expand_numbers(group: str, expected: list[int] | None) -> None:
    assert expand_numbers(group) == expected


@pytest.mark.parametrize(
    ("text", "group"),
    [
        ("see [12]", "12"),
        ("see [1, 2,3]", "1, 2,3"),
        ("see [4–6; 9]", "4–6; 9"),
        ("as in [3, p. 5]", "3"),
        ("as in [3, pp. 5–7]", "3"),
        ("[ 7 ]", "7"),
    ],
)
def test_numeric_group_pattern(text: str, group: str) -> None:
    m = NUMERIC_CITE_RE.search(text)
    assert m is not None and m.group(1) == group


@pytest.mark.parametrize("text", ["[a]", "[x, y]", "[1.5]", "[Knu84]"])
def test_numeric_group_pattern_rejects(text: str) -> None:
    assert NUMERIC_CITE_RE.search(text) is None


def test_ieee_bracket_range() -> None:
    m = BRACKET_RANGE_RE.search("see also [3]–[6].")
    assert m is not None and (m.group(1), m.group(2)) == ("3", "6")


def _ref(
    families: tuple[str, ...], year: str = "2017", *, truncated: bool = False, suffix: str | None = None
) -> ReferenceInfo:
    return ReferenceInfo(1, families, truncated, year, suffix)


@pytest.mark.parametrize(
    ("ref", "text", "hit"),
    [
        (_ref(("Vaswani", "Shazeer", "Parmar")), "Vaswani et al. (2017)", "Vaswani et al. (2017"),
        (_ref(("Vaswani", "Shazeer", "Parmar")), "(Vaswani et al., 2017)", "Vaswani et al., 2017"),
        (_ref(("Vaswani", "Shazeer", "Parmar")), "(Vaswani et al. 2017)", "Vaswani et al. 2017"),
        (_ref(("Vaswani", "Shazeer", "Parmar")), "Vaswani et al. [2017]", "Vaswani et al. [2017"),
        (
            _ref(("LeCun", "Bengio", "Hinton"), "2015"),
            "(LeCun, Bengio & Hinton 2015)",
            "LeCun, Bengio & Hinton 2015",
        ),
        (
            _ref(("Wilkinson", "Dumontier", "Aalbersberg", "Appleton"), "2016", truncated=True),
            "Wilkinson, Dumontier, Aalbersberg, Appleton et al. (2016)",
            "Wilkinson, Dumontier, Aalbersberg, Appleton et al. (2016",
        ),
        (_ref(("Fellegi", "Sunter"), "1969"), "Fellegi and Sunter (1969)", "Fellegi and Sunter (1969"),
        (_ref(("Fellegi", "Sunter"), "1969"), "(Fellegi & Sunter 1969)", "Fellegi & Sunter 1969"),
        (_ref(("Knuth",), "1984"), "Knuth (1984)", "Knuth (1984"),
        (_ref(("Knuth",), "1984"), "(Knuth, 1983, 1984)", "Knuth, 1983, 1984"),
        (
            _ref(("Devlin", "Chang", "Lee"), "2018", suffix="b"),
            "Devlin et al., 2018a,b",
            "Devlin et al., 2018a,b",
        ),
        (
            _ref(("Παπαδόπουλος", "Οικονόμου"), "2019"),
            "Παπαδόπουλος and Οικονόμου (2019)",
            "Παπαδόπουλος and Οικονόμου (2019",
        ),
        (_ref(("van den Oord", "Li"), "2018"), "van den Oord and Li (2018)", "van den Oord and Li (2018"),
    ],
)
def test_author_year_pattern_matches(ref: ReferenceInfo, text: str, hit: str) -> None:
    rx = author_year_pattern(ref)
    assert rx is not None
    m = rx.search(text)
    assert m is not None and m.group(0) == hit


@pytest.mark.parametrize(
    ("ref", "text"),
    [
        (_ref(("Knuth",), "1984"), "Knuth et al. (1984)"),
        (_ref(("Knuth",), "1984"), "Knuth and Lamport (1984)"),
        (_ref(("Knuth",), "1984"), "Knuth (19845)"),
        (_ref(("Ba",), "2015"), "Bahdanau (2015)"),
        (_ref(("Fellegi", "Sunter"), "1969"), "Fellegi et al. (1969)"),
        (_ref(("Vaswani", "Shazeer", "Parmar")), "Vaswani et al. (2018)"),
        (_ref(("Devlin", "Chang", "Lee"), "2018", suffix="b"), "Devlin et al., 2018a"),
        (_ref(("Smith", "Jones"), "2019"), "Smith (2019)"),
    ],
)
def test_author_year_pattern_rejects(ref: ReferenceInfo, text: str) -> None:
    rx = author_year_pattern(ref)
    assert rx is not None and rx.search(text) is None


def test_author_year_pattern_needs_author_and_year() -> None:
    assert author_year_pattern(_ref((), "2019")) is None
    assert author_year_pattern(ReferenceInfo(1, ("Smith",), False, None, None)) is None


@given(st.text(max_size=60))
def test_numeric_parsing_never_raises(text: str) -> None:
    for m in NUMERIC_CITE_RE.finditer(text):
        expand_numbers(m.group(1))


# -- anchors ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("cite.he2016deep", "he2016deep"),
        ("cite.0@wang2021cjk", "wang2021cjk"),
        ("cite.12@a@b", "a@b"),
        ("x", "x"),
    ],
)
def test_anchor_key(name: str, key: str) -> None:
    assert anchor_key(name) == key


# -- self-check helpers ----------------------------------------------------------------------------


def test_check_numbering() -> None:
    assert check_numbering([1, 2, 3]) is None
    assert check_numbering([None, None]) is None
    assert check_numbering([]) is None
    d = check_numbering([1, 2, 4])
    assert d is not None and d.args == {"count": "3", "expected": "3", "found": "4"}
    d = check_numbering([1, None])
    assert d is not None and d.args["found"] == "none"


def test_check_anchor_count_and_excluded() -> None:
    assert check_anchor_count(3, 0) is None and check_anchor_count(3, 3) is None
    d = check_anchor_count(3, 4)
    assert d is not None and d.args == {"count": "3", "anchors": "4"}
    assert check_excluded(0) is None
    d = check_excluded(2)
    assert d is not None and d.args == {"count": "2"}


def test_check_uncited_and_overlong() -> None:
    ds = check_uncited(["1", "2", "3"], {2})
    assert [d.args["label"] for d in ds] == ["1", "3"]
    ds = check_uncited(["1", "2", "3", "4"], {2}, uncheckable={1, 3})
    assert [(d.code, d.args) for d in ds] == [
        ("pdf.selfcheck.uncited_reference", {"label": "4"}),
        ("pdf.selfcheck.uncited_not_checkable", {"count": "2", "labels": "1, 3"}),
    ]
    out = check_overlong(["1", "2"], ["short", "x" * 20], 10)
    assert [(i, d.args) for i, d in out] == [(1, {"label": "2", "length": "20", "limit": "10"})]


def _decision(kind: str, ambiguous: bool) -> JoinDecision:
    return JoinDecision(
        kind=kind, rule_id="r", line=1, offset=0, left="a", right="b", result="ab", ambiguous=ambiguous
    )


def test_check_dehyphenation_counts_ambiguous_word_breaks_only() -> None:
    assert check_dehyphenation([_decision("dictionary_joined", False)]) is None
    d = check_dehyphenation(
        [
            _decision("fallback_joined", True),
            _decision("compound_words", True),
            _decision("url_continued", True),
        ]
    )
    assert d is not None and d.args == {"count": "2"}


@pytest.mark.parametrize(
    ("text", "expected", "stripped"),
    [
        ("A. Author. Title. Journal, 2019. Cited on pages 3, 5.", "A. Author. Title. Journal, 2019.", True),
        ("A. Author. Title. Journal, 2019. (Cited on p. 3.)", "A. Author. Title. Journal, 2019.", True),
        ("A. Author. Title. Journal, 2019, cited on pages 3 and 5", "A. Author. Title. Journal, 2019", True),
        ("A. Author. Title. Journal, 2019.", "A. Author. Title. Journal, 2019.", False),
        ("Cited on page 3.", "Cited on page 3.", False),
    ],
)
def test_strip_backref(text: str, expected: str, stripped: bool) -> None:
    assert strip_backref(text) == (expected, stripped)


@pytest.mark.parametrize(
    ("font", "style"),
    [
        ("ABCDEF+SFTI1095", "italic"),
        ("CMTI10", "italic"),
        ("NimbusRomNo9L-ReguItal", "italic"),
        ("LinLibertineTI", "italic"),
        ("Times-Italic", "italic"),
        ("Helvetica-Oblique", "italic"),
        ("SFRM1095", "roman"),
        ("LinLibertineT", "roman"),
        ("NimbusRomNo9L-Regu", "roman"),
        ("SFTT1000", "mono"),
        ("Courier", "mono"),
    ],
)
def test_font_style(font: str, style: str) -> None:
    assert font_style(font) == style


def _styles(spec: list[tuple[str, str]]) -> tuple[str, tuple[str, ...]]:
    text = "".join(t for t, _ in spec)
    styles: list[str] = []
    for t, s in spec:
        styles.extend("" if c == " " else s for c in t)
    return text, tuple(styles)


def test_title_crossing_a_typeface_boundary() -> None:
    text, st_ = _styles([("A Theory for Record Linkage. ", "roman"), ("J. Amer. Statist", "italic")])
    assert title_crosses_typeface(text, st_, (0, len(text)))
    text, st_ = _styles([("LaTeX: A Document Preparation System", "italic"), (", 2nd ed. Reading", "roman")])
    assert title_crosses_typeface(text, st_, (0, len(text)))
    # an italic word inside a roman title switches twice
    text, st_ = _styles([("Growth of ", "roman"), ("E. coli", "italic"), (" in media", "roman")])
    assert not title_crosses_typeface(text, st_, (0, len(text)))
    # a trailing italic word without punctuation at the switch
    text, st_ = _styles([("Studies of ", "roman"), ("Drosophila", "italic")])
    assert not title_crosses_typeface(text, st_, (0, len(text)))
    text, st_ = _styles([("Deep learning", "roman")])
    assert not title_crosses_typeface(text, st_, (0, len(text)))


@pytest.mark.parametrize("label", ["WPN+19", "WPN + 19", "WPN^{+}19", " WPN +19 "])
def test_normalize_label(label: str) -> None:
    assert normalize_label(label) == "WPN+19"


@pytest.mark.parametrize(
    ("text", "group"),
    [("chess (9, 13) and", "9, 13"), ("go (26).", "26"), ("shogi (1–3)", "1–3"), ("x (a, b)", None)],
)
def test_parenthesised_numeric_group(text: str, group: str | None) -> None:
    m = PAREN_NUMERIC_RE.search(text)
    assert (m.group(1) if m else None) == group


def _line(text: str, page: int = 1, order: int = 0, math: bool = False):  # type: ignore[no-untyped-def]
    from dataclasses import replace

    from citeproof.extract.pdf.lines import build_lines
    from tests.unit.pdf_layout.helpers import word

    ws = [word(t, 7200 + 3000 * j, 10000, index=j) for j, t in enumerate(text.split(" "))]
    (ln,) = build_lines(ws, page=page, column=0)
    return replace(ln, order=order, math=math)


def test_equation_labels_need_maths_or_an_equals_sign() -> None:
    lines = [_line("v = f(s) (1)"), _line("as shown in (2)"), _line("x y (3)", math=True)]
    assert equation_labels(lines) == {1, 3}


def test_front_matter_ends_at_the_abstract_of_the_first_page() -> None:
    lines = [_line("A Study", order=0), _line("Abstract", order=3), _line("Abstract", page=2, order=0)]
    assert front_matter_end(lines) == (1, 3)
    assert front_matter_end([_line("Body text", order=0)]) is None


def test_line_marks_are_lines_opening_with_a_superscript() -> None:
    lines = [_line("^{1} DeepMind, London", page=1), _line("text^{2} here", page=1), _line("^{3}x y", page=2)]
    assert line_marks(lines) == {(1, 1), (2, 3)}
