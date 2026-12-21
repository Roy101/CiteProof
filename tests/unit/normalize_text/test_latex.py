"""Unit tests for ``core.normalize.latex`` (LaTeX -> Unicode, verbatim fields, brace groups)."""

from __future__ import annotations

import pytest

from citeproof.core.normalize.latex import (
    DECODE,
    DECODE_FALLBACK,
    DECODE_RENDERED,
    MAX_NESTING,
    VERBATIM,
    LatexMacro,
    LatexProfile,
    brace_groups,
    decode_field,
    decode_latex,
    encode_non_ascii,
    latex_to_text,
    nesting_depth,
    outer_group_span,
    strip_braces,
    unknown_macros,
)

R = LatexProfile.RENDERED

# The .bst macro table of docs/research/09 section 4.3 (owned by formats.bbl; reproduced here
# only to show that the decoder reproduces the note's examples when given that table).
BST_MACROS = (
    LatexMacro("bibinfo", "{{", "%(2)s"),
    LatexMacro("BIBand", "", " and "),
)

# docs/research/09 section 4.3, ``test_l2t.py`` (pylatexenc 2.11, verified live).
NOTE09_CASES = [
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
    ("\\unknownmacro{arg} text", "arg text"),
    ("Smith\\protect\\BIBand Jones", "Smith and Jones"),
    ("{\\o}ster {\\aa}s {\\ss}", "\u00f8ster \u00e5s \u00df"),
    ("\\v{S}koda \\u{a} \\={a} \\.{z}", "\u0160koda \u0103 \u0101 \u017c"),
    ('Na\\"{\\i}ve', "Na\u00efve"),
]


@pytest.mark.parametrize(("raw", "expected"), NOTE09_CASES)
def test_note09_latex_to_text(raw: str, expected: str) -> None:
    assert latex_to_text(raw, profile=R, extra_macros=BST_MACROS) == expected


def test_note09_unknown_macros_reported() -> None:
    result = decode_latex("\\unknownmacro{arg} text", profile=R)
    assert result.unknown_macros == ("unknownmacro",)
    assert result.reasons == ("unknown_macro_dropped",)
    # without the BIBand rule the macro is dropped silently by pylatexenc, but reported here
    assert unknown_macros("Smith\\protect\\BIBand Jones", profile=R) == ("BIBand",)
    assert unknown_macros("Smith\\protect\\BIBand Jones", profile=R, extra_macros=BST_MACROS) == ()
    assert decode_latex("\\emph{x} {\\em y} \\TeX").unknown_macros == ()


def test_note09_glue_removed_in_rendered_profile() -> None:
    raw = "A\\hskip 1em plus 0.5em minus 0.4em\\relax B 30:\\penalty0 5998"
    assert latex_to_text(raw, profile=R) == "A B 30: 5998"


def test_rendered_profile_keeps_tex_comments() -> None:
    assert latex_to_text("a % comment\nb", profile=R) == "a b"


def test_field_profile_math_verbatim_note11() -> None:
    # VERIFICATION_PROTOCOL.md 8.1 step 1 / docs/research/11 section 1.2: math kept verbatim
    result = decode_latex(r"The {\em Effect} of $\alpha$-decay on \textbf{X} \& Y")
    assert result.text == r"The Effect of $\alpha$-decay on X & Y"
    assert result.transforms == (DECODE,)
    assert decode_latex("x", profile=R).transforms == (DECODE_RENDERED,)


def test_note06_gotcha_dois_and_urls_survive() -> None:
    # bibtexparser's LatexDecodingMiddleware cut these at '%' (docs/research/06 section 1.1.6)
    assert decode_field("url", "https://x.org/a_b%20c").text == "https://x.org/a_b%20c"
    assert decode_field("doi", "10.1000/a%b_c").text == "10.1000/a%b_c"
    assert decode_field("DOI", "10.1000/a%b_c").transforms == (VERBATIM,)
    for name in ("eprint", "file", "urlraw", "verba"):
        assert decode_field(name, "x~y%z_{w}").text == "x~y%z_{w}"
    # a \url inside a decoded field keeps its argument verbatim
    assert decode_field("howpublished", r"\url{https://x.org/a_b%20c~d}").text == "https://x.org/a_b%20c~d"
    assert latex_to_text(r"see \path{/a_b/%c} and \verb|a%b~c|") == "see /a_b/%c and a%b~c"
    assert latex_to_text(r"\doi{10.1000/a%b_c}") == "doi:10.1000/a%b_c"


def test_note06_title_decoding() -> None:
    title = r"The {DNA} of {B}ayesian M{\"u}ller"
    assert latex_to_text(title) == "The DNA of Bayesian M\u00fcller"


def test_field_profile_percent_is_literal() -> None:
    # BibTeX does not treat % in a field value as a comment; nothing after it may be lost
    assert latex_to_text("50% of {DNA} is \\% here") == "50% of DNA is % here"


def test_base_macro_table() -> None:
    assert latex_to_text(r"\mbox{a} b") == "a b"
    assert latex_to_text(r"{\noopsort{1999}}Title") == "Title"
    assert latex_to_text("A & B") == "A & B"
    assert latex_to_text(r"\LaTeX{} and \BibTeX") == "LaTeX and BibTeX"
    assert latex_to_text(r"{\sc Small} {\bf Bold} \textsc{Caps}") == "Small Bold Caps"
    assert latex_to_text(r"\S{} 3 \copyright") == "\u00a7 3 \u00a9"
    assert latex_to_text(r"\S 3") == "\u00a73"  # TeX skips the space after a control word


def test_extra_macros_override_and_literal_percent() -> None:
    extra = (LatexMacro("pct", "", "50%"), LatexMacro("TeX", "", "TEX"))
    assert latex_to_text(r"\pct{} \TeX", extra_macros=extra) == "50% TEX"


def test_placeholder_sentinels_in_input_survive() -> None:
    raw = "a\ue000b\ue0010\ue001 \\url{x}"
    assert latex_to_text(raw) == "a\ue000b\ue0010\ue001 x"


def test_unbalanced_and_odd_input_does_not_raise() -> None:
    for raw in ["{", "}", "a{b", "$x", "\\", '\\"', "\\url{", "\\verb|x", "}}}{{{", "\\begin{x}", "\\href{a"]:
        assert isinstance(latex_to_text(raw), str)
    assert latex_to_text("\\url{a") == "a"  # pylatexenc reads the open group as text


def test_deep_nesting_uses_fallback() -> None:
    raw = "{" * 500 + r"x \& \foo y~z" + "}" * 500
    assert nesting_depth(raw) == 500
    result = decode_latex(raw)
    assert result.fallback
    assert result.transforms == (DECODE_FALLBACK,)
    assert result.text == "x & y z"
    assert result.unknown_macros == ("foo",)
    shallow = "{" * MAX_NESTING + "x" + "}" * MAX_NESTING
    assert not decode_latex(shallow).fallback
    assert nesting_depth(r"\begin{a}\begin{b}{x}\end{b}\end{a}") == 3


def test_output_whitespace_and_nfc() -> None:
    assert latex_to_text("  a \n\n b\\\\c  ") == "a b c"
    assert latex_to_text('M\\"{u}ller') == "M\u00fcller"  # composed, not u + U+0308


def test_strip_braces() -> None:
    assert strip_braces(r"The {DNA} of {B}ayes") == "The DNA of Bayes"
    assert strip_braces(r"a \{b\} {c}") == r"a \{b\} c"
    assert strip_braces(r"x\\{y}") == r"x\\y"
    assert strip_braces(strip_braces(r"{{a}}\{")) == strip_braces(r"{{a}}\{")


def test_brace_groups_classification() -> None:
    raw = r"The {DNA} of \emph{x} {\"O}ber \href{a}{b} {G}aussian $\frac{1}{2}$ \foo {Y} {Z}"
    groups = brace_groups(raw)
    summary = [(g.raw, g.is_argument, g.is_special) for g in groups]
    assert summary == [
        ("{DNA}", False, False),
        ("{x}", True, False),
        ('{\\"O}', False, True),
        ("{a}", True, False),
        ("{b}", True, False),
        ("{G}", False, False),
        ("{Y}", True, False),
        ("{Z}", False, False),
    ]
    for group in groups:
        assert raw[group.start : group.end] == group.raw


def test_brace_groups_edge_cases() -> None:
    assert brace_groups("{unbalanced") == ()
    assert [g.raw for g in brace_groups(r"\"{u} \'e {A}")] == ["{u}", "{A}"]
    assert brace_groups(r"\"{u}")[0].is_argument
    assert [g.is_argument for g in brace_groups(r"\textbf {A} {B}")] == [True, False]
    assert [g.raw for g in brace_groups(r"\cite[p.~3]{key} {X}")] == ["{key}", "{X}"]
    assert brace_groups(r"\cite[p.~3]{key}")[0].is_argument
    assert brace_groups(r"\{not a group\} {Y}")[0].raw == "{Y}"


def test_outer_group_span() -> None:
    assert outer_group_span("{The {DNA}}") == (1, 10)
    assert outer_group_span("  {x}  ") == (3, 4)
    assert outer_group_span("{A} {B}") is None
    assert outer_group_span("plain") is None
    assert outer_group_span("") is None
    assert outer_group_span("{unbalanced") is None


def test_encode_non_ascii() -> None:
    # VERIFICATION_PROTOCOL.md 14.5 step 5: braces around every encoded character
    assert encode_non_ascii("M\u00fcller") == 'M{\\"u}ller'
    assert encode_non_ascii("Erd\u0151s") == "Erd{\\H{o}}s"
    assert encode_non_ascii("\u0141ukasz") == "{\\L}ukasz"
    assert encode_non_ascii("a & b % c") == "a & b % c"  # ASCII untouched
    assert encode_non_ascii("\u4e2d\u6587") == "\u4e2d\u6587"  # no LaTeX form: kept
    # round trip through the decoder
    for value in ("M\u00fcller", "Erd\u0151s", "\u0141ukasz", "\u00c7etin", "Jos\u00e9"):
        assert latex_to_text(encode_non_ascii(value)) == value
