"""The ``.bbl`` macro tables, apacite's conditional macros and the shared source helper."""

from __future__ import annotations

import pytest

from citeproof.core.normalize.latex import LatexProfile, decode_latex
from citeproof.formats.bbl.macros import (
    BIBLATEX_MACROS,
    BST_MACROS,
    CONDITIONAL_EXPAND,
    MACRO_NAMES,
    BblSource,
    decode_bbl_text,
    decode_biblatex_value,
    expand_conditional_macros,
    read_group,
    strip_comments,
)

# Research note 09 section 4.3: the LaTeX -> text cases verified with pylatexenc 2.11, decoded
# here with the full style macro table (``rendered`` profile).
NOTE09_L2T = [
    ('G{\\"o}del', "G\u00f6del"),
    ('G\\"odel', "G\u00f6del"),
    ("Jos{\\'e} M\\\"{u}ller", "Jos\u00e9 M\u00fcller"),
    ("{\\L}ukasz", "\u0141ukasz"),
    ("Erd\\H{o}s", "Erd\u0151s"),
    ("\\c{C}etin", "\u00c7etin"),
    ("Sorting \\& Search", "Sorting & Search"),
    ("$\\mathcal{O}(n \\log n)$", "\U0001d4aa(n log n)"),
    ("$\\alpha$-stable $x^2_i$", "\u03b1-stable x^2_i"),
    ("\\emph{Proc.} and \\textit{Nature} \\textbf{30}", "Proc. and Nature 30"),
    ("pp.~101--115---ok", "pp. 101\u2013115\u2014ok"),
    ("``quoted''", "\u201cquoted\u201d"),
    ("{\\TeX}book", "TeXbook"),
    ("50\\% \\_x \\# \\$", "50% _x # $"),
    ("\\url{https://x.org/a_b}", "https://x.org/a_b"),
    ("\\bibinfo{title}{Hello} \\newblock \\bibinfo{year}{2020}", "Hello 2020"),
    ("\\href{https://doi.org/10.1/x}{doi:\\nolinkurl{10.1/x}}", "doi:10.1/x"),
    ("Smith\\protect\\BIBand Jones", "Smith and Jones"),
    ("{\\o}ster {\\aa}s {\\ss}", "\u00f8ster \u00e5s \u00df"),
    ("\\v{S}koda \\u{a} \\={a} \\.{z}", "\u0160koda \u0103 \u0101 \u017c"),
    ('Na\\"{\\i}ve', "Na\u00efve"),
]


@pytest.mark.parametrize(("raw", "expected"), NOTE09_L2T)
def test_note09_latex_to_text(raw: str, expected: str) -> None:
    decoded = decode_bbl_text(raw)
    assert decoded.text == expected
    assert decoded.unknown_macros == ()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("A\\hskip 1em plus 0.5em minus 0.4em\\relax B", "A B"),
        ("30:\\penalty0 5998", "30: 5998"),
        ("\\showarticletitle{T}. \\showISBNx{978-0}\\showDOI{10.1/x}", "T. 10.1/x"),
        ("\\showeprint[arxiv]{2101.00001}", "arXiv:2101.00001"),
        ("\\DOIprefix\\doi{10.1/x}", "doi:10.1/x"),
        ("\\URLprefix\\url{https://x.org}", "URL: https://x.org"),
        ("Smith\\natexlab{a}", "Smitha"),
        ("\\BIBforeignlanguage{german}{Titel}", "Titel"),
        ("Gomez, A\\BPBI N.\\BDBL {}Polosukhin, I.", "Gomez, A. N., \u2026 Polosukhin, I."),
        ("\\BIn{} \\BPGS\\ 1--2 \\BEDS", "In pp. 1\u20132 Eds."),
        ("Fellegi \\harvardand\\ Sunter \\harvardyearleft 1969\\harvardyearright", "Fellegi & Sunter (1969)"),
        ("\\bibfield{author}{\\bibinfo{person}{A. B}, {and} \\bibinfo{person}{C. D}.}", "A. B, and C. D."),
        ("Gar\\bibnamedelima Mar\\bibinitperiod{} 1\\bibrangedash 2", "Gar Mar. 1\u20132"),
        ("\\PrintBackRefs{\\CurrentBib}\\APACinsertmetastar{x}", ""),
    ],
)
def test_style_macros(raw: str, expected: str) -> None:
    decoded = decode_bbl_text(raw)
    assert decoded.text == expected
    assert decoded.unknown_macros == ()


def test_unknown_macros_are_listed() -> None:
    decoded = decode_bbl_text("\\unknownmacro{arg} text")
    assert decoded.text == "arg text"
    assert decoded.unknown_macros == ("unknownmacro",)
    assert decoded.reasons == ("unknown_macro_dropped",)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("\\APACjournalVolNumPages{J}{30}{}{5--6}", "J, 30, 5\u20136"),
        ("\\APACjournalVolNumPages{J}{30}{2}{5--6}", "J, 30(2), 5\u20136"),
        ("\\APACjournalVolNumPages{J}{}{}{}", "J"),
        ("\\APACaddressPublisher{Reading, MA}{Addison-Wesley}", "Reading, MA: Addison-Wesley"),
        ("\\APACaddressPublisher{}{Springer}", "Springer"),
        ("\\APACaddressPublisher{Paris}{}", "Paris"),
        ("\\APACaddressPublisher{}{}", ""),
        ("\\APACaddressInstitution{Boston}{MIT}", "Boston: MIT"),
        ("\\APACrefYearMonthDay{2020}{}{}", "(2020)"),
        ("\\APACrefYearMonthDay{2020}{March}{5}", "(2020, March 5)"),
        ("\\APACrefYear{2020}", "(2020)"),
    ],
)
def test_apacite_conditional_macros(raw: str, expected: str) -> None:
    decoded = decode_bbl_text(raw)
    assert decoded.text == expected
    if raw.startswith(("\\APACjournal", "\\APACaddress", "\\APACrefYearMonthDay")):
        assert decoded.transforms[0] == CONDITIONAL_EXPAND
    else:
        assert CONDITIONAL_EXPAND not in decoded.transforms


def test_conditional_rewrite_edge_cases() -> None:
    assert expand_conditional_macros("\\APACaddressPublisher{A}") == ("\\APACaddressPublisher{A}", False)
    assert expand_conditional_macros("no macros \\% here") == ("no macros \\% here", False)
    nested, changed = expand_conditional_macros("\\APACaddressPublisher{\\APACaddressPublisher{a}{b}}{c}")
    assert changed and nested == "{{a}: {b}}: {c}"
    assert expand_conditional_macros("trailing \\")[0] == "trailing \\"


def test_biblatex_values_decode_like_bib_values() -> None:
    raw = "On {B}ayesian $\\mathcal{O}(n)$ \\& 101\\bibrangedash 115"
    assert decode_biblatex_value(raw).text == "On Bayesian $\\mathcal{O}(n)$ & 101\u2013115"
    # the same value written in a .bib file
    assert decode_latex("On {B}ayesian $\\mathcal{O}(n)$ \\& 101--115", profile=LatexProfile.FIELD).text == (
        "On Bayesian $\\mathcal{O}(n)$ & 101\u2013115"
    )


def test_tables_are_consistent() -> None:
    names = [m.name for m in BST_MACROS]
    assert len(names) == len(set(names))
    assert {m.name for m in BIBLATEX_MACROS} <= set(names)
    assert list(MACRO_NAMES) == sorted(set(names))
    assert all(set(m.argspec) <= {"{", "["} for m in BST_MACROS)


def test_read_group() -> None:
    assert read_group("  {a{b}c} rest", 0) == ("a{b}c", 9)
    assert read_group("{a\\}b}", 0) == ("a\\}b", 6)
    assert read_group("{open", 0) is None
    assert read_group("x{a}", 0) is None
    assert read_group("", 0) is None
    # % is data unless comments are enabled (biber structure, not typeset URLs)
    assert read_group("{a%}\n}", 0) == ("a%", 4)
    assert read_group("{a%}\n}", 0, comments=True) == ("a%}\n", 6)
    assert read_group("% {x}\n {y}", 0, comments=True) == ("y", 10)
    assert read_group("{a % open", 0, comments=True) is None


def test_strip_comments() -> None:
    assert strip_comments("a%x\n   b\\%c") == "ab\\%c"
    assert strip_comments("{%\n  {x}%\n}") == "{{x}}"
    assert strip_comments("end %") == "end "


def test_source_offsets() -> None:
    source = BblSource("a\u00fc\nb\u20ac c".encode(), path="x.bbl")
    assert source.encoding == "utf-8" and source.diagnostics == ()
    assert source.line(0) == 1 and source.line(3) == 2
    assert source.column(4) == 2
    assert [source.byte(i) for i in range(len(source.text) + 1)] == [0, 1, 3, 4, 5, 8, 9, 10]
    loc = source.location(3, 5, logical="k")
    assert (loc.line, loc.column, loc.end_line, loc.end_column, loc.byte_start, loc.byte_end) == (
        2,
        1,
        2,
        3,
        4,
        8,
    )
    assert source.byte(999) == 10
