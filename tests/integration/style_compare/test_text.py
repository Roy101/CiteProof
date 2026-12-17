# Look-alike characters (Greek letters drawn with Latin glyphs, no-break spaces) are the subject here.
# ruff: noqa: RUF001
"""Text preparation, token comparison, style traits and the rendering order of the render stage."""

from __future__ import annotations

import pytest

from citeproof.model.document import StyleRef
from citeproof.model.enums import StyleKind
from citeproof.model.render import RenderedEntry
from citeproof.pipeline.stages.render import (
    compare_texts,
    comparison_text,
    parse_bst_traits,
    parse_csl_traits,
    style_facts,
)
from citeproof.render.base import ResolvedStyle, StyleUnavailable
from citeproof.render.styles import StyleResolver

EN_DASH = "\N{EN DASH}"
LQ, RQ = "\N{LEFT DOUBLE QUOTATION MARK}", "\N{RIGHT DOUBLE QUOTATION MARK}"
LS, RS = "\N{LEFT SINGLE QUOTATION MARK}", "\N{RIGHT SINGLE QUOTATION MARK}"


# --------------------------------------------------------------------------- preparation
def test_tex_quotes_become_typographic_quotes() -> None:
    text = comparison_text("``Deep learning,'' in `Proc.' O'Brien", tex=True, doi_forms=False)
    assert text == f"{LQ}Deep learning,{RQ} in {LS}Proc.{RS} O{RS}Brien"


def test_quotes_are_kept_for_text_not_from_latex() -> None:
    assert comparison_text("'a' \"b\"", tex=False, doi_forms=False) == "'a' \"b\""


@pytest.mark.parametrize(
    ("raw", "canonical"), [("LATEX", "LaTeX"), ("latex", "LaTeX"), ("BIBTEX", "BibTeX"), ("TEX", "TeX")]
)
def test_tex_logos_are_case_folded(raw: str, canonical: str) -> None:
    assert comparison_text(f"The {raw} Companion", tex=False, doi_forms=False) == f"The {canonical} Companion"


def test_tex_logo_inside_a_word_is_untouched() -> None:
    assert comparison_text("Contexts and texture", tex=False, doi_forms=False) == "Contexts and texture"


def test_greek_letters_drawn_with_latin_glyphs_are_folded() -> None:
    rendered = "Γιώργoς Eλϵ́νη"
    printed = "Γιώργος Ελένη"
    a = comparison_text(rendered, tex=True, doi_forms=False)
    b = comparison_text(printed, tex=False, doi_forms=False)
    assert a == b


def test_doi_forms_are_unified_only_on_request() -> None:
    a = comparison_text("x. doi:10.1109/CVPR.2016.90", tex=True, doi_forms=True)
    b = comparison_text("x. https://doi.org/10.1109/CVPR.2016.90", tex=False, doi_forms=True)
    assert a == b
    assert comparison_text("https://doi.org/10.1/x", tex=False, doi_forms=False).startswith("https")


def test_whitespace_and_invisible_characters() -> None:
    assert comparison_text(" a  b​ c\n d ", tex=False, doi_forms=False) == "a b c d"


def test_preparation_is_idempotent() -> None:
    text = "``A'' -- ϵ LATEX doi:10.1/x"
    once = comparison_text(text, tex=True, doi_forms=True)
    assert comparison_text(once, tex=True, doi_forms=True) == once


# --------------------------------------------------------------------------- comparison
def test_identical_texts() -> None:
    assert compare_texts("A. B, pp. 1" + EN_DASH + "5.", "A. B, pp. 1" + EN_DASH + "5.", pdf=True) == (
        1.0,
        (),
    )


def test_missing_en_dash_is_a_difference() -> None:
    ratio, ops = compare_texts(f"pp. 770{EN_DASH}778.", "pp. 770-778.", pdf=False)
    assert ratio < 1
    assert [(o.op, o.expected, o.actual) for o in ops] == [("replace", f"770 {EN_DASH} 778", "770-778")]


def test_swapped_authors_are_a_difference() -> None:
    ratio, ops = compare_texts(
        "A. Smith, B. Jones, and C. Lee.", "B. Jones, A. Smith, and C. Lee.", pdf=False
    )
    assert ratio < 1
    assert ops


def test_case_and_diacritics_count() -> None:
    assert compare_texts("Deep learning", "Deep Learning", pdf=False)[0] < 1
    assert compare_texts("Jürgen", "Jurgen", pdf=False)[0] < 1


def test_whitespace_only_differences_are_tolerated() -> None:
    ratio, ops = compare_texts("doi: 10.1109/CVPR.2016.90.", "doi: 10. 1109/CVPR.2016.90.", pdf=True)
    assert (ratio, ops) == (1.0, ())


def test_pdf_accent_glyph_is_tolerated_only_on_the_pdf_side() -> None:
    expected, actual = "Thị Minh", "Thi. Minh"
    assert compare_texts(expected, actual, pdf=True) == (1.0, ())
    assert compare_texts(expected, actual, pdf=False)[0] < 1
    # a missing accent without a stray glyph is a real difference
    assert compare_texts(expected, "Thi Minh", pdf=True)[0] < 1


def test_ratio_is_symmetric_and_bounded() -> None:
    a, b = "A. Smith and B. Jones. Title. 2020.", "Smith, A., Jones, B.: Title (2020)"
    ra, _ = compare_texts(a, b, pdf=False)
    rb, _ = compare_texts(b, a, pdf=False)
    assert ra == rb
    assert 0 <= ra < 1


# --------------------------------------------------------------------------- .bst traits
BST = b"""% a small style
ENTRY
  { author title journal year % comment field
    pages }
  {}
  { label }
FUNCTION {format.title}
{ title empty$
    { "" }
    { title "t" change.case$ }
  if$
}
READ
SORT
"""


def test_bst_traits_entry_fields_sort_and_title_case() -> None:
    traits = parse_bst_traits(BST)
    assert traits.fields == ("author", "crossref", "journal", "pages", "title", "year")
    assert traits.sorted_list is True
    assert traits.sentence_case_titles is True


def test_bst_traits_commented_commands_do_not_count() -> None:
    data = b"""ENTRY { title } {} {}
FUNCTION {format.title}
{ title
%%  { "t" change.case$ }
  "title" bibinfo.check
}
% SORT
ITERATE {call.type$}
"""
    traits = parse_bst_traits(data)
    assert traits.sorted_list is False
    assert traits.sentence_case_titles is False


def test_bst_traits_title_function_with_case_change() -> None:
    data = b"""ENTRY { title } {} {}
FUNCTION {format.article.title}
{ title duplicate$ empty$ 'skip$ { "t" change.case$ } if$ }
FUNCTION {format.booktitle}
{ booktitle "t" change.case$ }
"""
    assert parse_bst_traits(data).sentence_case_titles is True
    only_book = b'ENTRY { booktitle } {} {}\nFUNCTION {format.booktitle}\n{ booktitle "t" change.case$ }\n'
    assert parse_bst_traits(only_book).sentence_case_titles is False


def test_bst_without_entry_block_has_no_field_list() -> None:
    assert parse_bst_traits(b"READ\n").fields == ()


# --------------------------------------------------------------------------- CSL traits
@pytest.fixture(scope="module")
def resolver() -> StyleResolver:
    return StyleResolver(bst_locator=lambda name: (_ for _ in ()).throw(AssertionError("no .bst here")))


@pytest.mark.parametrize(
    ("style", "cls", "order"),
    [
        ("csl:ieee", "numeric", "citation"),
        ("csl:apa", "author-year", "alphabetical"),
        ("csl:nlm-citation-sequence", "numeric", "citation"),
        ("csl:chicago-author-date", "author-year", "alphabetical"),
    ],
)
def test_csl_traits_of_vendored_styles(resolver: StyleResolver, style: str, cls: str, order: str) -> None:
    resolved = resolver.resolve(style)
    assert isinstance(resolved, ResolvedStyle)
    facts = style_facts(resolved)
    assert (facts.style_class, facts.reference_order) == (cls, order)
    assert facts.style == style
    assert facts.backend == "unknown"
    assert facts.style_fields == ()


def test_csl_traits_from_source() -> None:
    csl = b"""<style><info><category citation-format="note"/></info>
<bibliography><sort><key variable="author"/></sort><layout><text variable="title" text-case="title"/></layout></bibliography></style>"""
    traits = parse_csl_traits(csl)
    assert (traits.style_class, traits.reference_order, traits.title_case_transform) == (
        "note",
        "alphabetical",
        "title",
    )
    numbered = b"""<style><info><category citation-format="numeric"/></info>
<bibliography><sort><key variable="citation-number"/></sort><layout/></bibliography></style>"""
    assert parse_csl_traits(numbered).reference_order == "citation"
    assert parse_csl_traits(b"<style/>").reference_order == "unknown"


# --------------------------------------------------------------------------- style facts
def _bst(name: str, data: bytes) -> ResolvedStyle:
    import hashlib

    ref = StyleRef(kind=StyleKind.BST, name=name, sha256=hashlib.sha256(data).hexdigest(), source="user")
    return ResolvedStyle(ref=ref, data=data, requested=name, location=f"{name}.bst")


def test_known_bst_class_comes_from_the_table() -> None:
    facts = style_facts(_bst("unsrt", b"ENTRY { title } {} {}\nITERATE {call.type$}\n"))
    assert (facts.style, facts.backend, facts.style_class, facts.reference_order) == (
        "unsrt",
        "bibtex",
        "numeric",
        "citation",
    )
    assert facts.title_case_transform == "as-is"


@pytest.mark.parametrize(
    ("labels", "cls"),
    [
        ((None, None), "numeric"),
        (("[1]", "[2]"), "numeric"),
        (("Smith et al.(2020)", "Doe(1999a)"), "author-year"),
        (("Knu84", "[Lam94]"), "alphabetic"),
        (("a b c", "[1]"), "unknown"),
    ],
)
def test_unknown_bst_class_comes_from_rendered_labels(labels: tuple[str | None, ...], cls: str) -> None:
    entries = [RenderedEntry(key=f"k{i}", label=lb, text="t") for i, lb in enumerate(labels)]
    assert style_facts(_bst("mylab", BST), entries).style_class == cls
    assert style_facts(_bst("mylab", BST)).style_class == "unknown"


def test_unavailable_style_facts() -> None:
    ref = StyleRef(kind=StyleKind.BST, name="plainnat", source="kpsewhich")
    facts = style_facts(StyleUnavailable(ref=ref, reason="not installed"))
    assert (facts.style, facts.backend, facts.style_class, facts.style_fields) == (
        "plainnat",
        "bibtex",
        "author-year",
        (),
    )
    csl = StyleUnavailable(ref=StyleRef(kind=StyleKind.CSL, name="x", source="user"), reason="r")
    assert style_facts(csl).style == "csl:x"
