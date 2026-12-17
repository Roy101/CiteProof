"""Brace protection and LaTeX encoding of adopted registry values (VERIFICATION_PROTOCOL.md
section 14.5)."""

from __future__ import annotations

import pytest

from citeproof.core.corrections.protect import (
    balanced,
    delimit,
    encode_text,
    escape_specials,
    format_value,
    has_accent_macros,
    inner_value,
    needs_latex,
    protect_names,
    protect_title,
)


def title(original: str | None, registry: str, *, latex: bool = True) -> tuple[str, tuple[str, ...]]:
    out = format_value("title", registry, original_raw=original, delimiter="brace", latex=latex)
    assert out is not None
    return out.raw, out.dropped


class TestTitleProtection:
    def test_whole_word_group_is_reapplied(self) -> None:
        raw, dropped = title(
            "{Deep Residual Learning for {ImageNet} Recognition}",
            "Deep residual learning for imagenet recognition",
        )
        assert raw == "{Deep residual learning for {ImageNet} recognition}"
        assert dropped == ()

    def test_user_casing_wins_over_registry_casing(self) -> None:
        raw, _ = title("{Pre-training of {BERT} models}", "Pre-Training of Bert Models for Language")
        assert raw == "{Pre-Training of {BERT} Models for Language}"

    def test_partial_word_group(self) -> None:
        raw, dropped = title("{A {G}aussian Process}", "A Gaussian process: Graphs and Gauges")
        assert raw == "{A {G}aussian process: Graphs and Gauges}"
        assert dropped == ()

    def test_partial_group_does_not_match_inside_another_word(self) -> None:
        # The {G} of "Gaussian" must not land on the g of "Learning".
        raw, dropped = title("{{G}aussian}", "Learning without Gaussians")
        assert raw == "{Learning without Gaussians}"
        assert dropped == ("{G}",)

    def test_suffix_group(self) -> None:
        raw, _ = title("{Bayes{ian} Methods}", "Bayesian methods")
        assert raw == "{Bayes{ian} methods}"

    def test_multi_word_group(self) -> None:
        raw, _ = title("{Advances in {Neural Networks}}", "Advances in neural networks, part 2")
        assert raw == "{Advances in {Neural Networks}, part 2}"

    def test_group_with_punctuation(self) -> None:
        raw, _ = title("{Language Models: {GPT-3}}", "Language models: GPT-3 and beyond")
        assert raw == "{Language models: {GPT-3} and beyond}"

    def test_each_occurrence_used_once(self) -> None:
        raw, dropped = title("{{DNA} and {DNA}}", "DNA, RNA and DNA")
        assert raw == "{{DNA}, RNA and {DNA}}"
        assert dropped == ()

    def test_missing_group_is_dropped_and_reported(self) -> None:
        raw, dropped = title("{On {LSTM} Networks}", "On recurrent networks")
        assert raw == "{On recurrent networks}"
        assert dropped == ("{LSTM}",)

    def test_double_braced_original_gives_double_braced_title(self) -> None:
        raw, _ = title("{{Attention Is All You Need}}", "Attention is all you need")
        assert raw == "{{Attention is all you need}}"

    def test_diacritics_fold_for_matching(self) -> None:
        raw, _ = title('{The {Schr\\"odinger} Equation}', "The Schrödinger equation")
        assert raw == '{The {Schr\\"odinger} equation}'

    def test_command_arguments_are_not_protection(self) -> None:
        raw, dropped = title("{An \\emph{Important} Result}", "An important result")
        assert raw == "{An important result}"
        # Not protection, but markup the registry text cannot carry: reported as dropped.
        assert dropped == ("\\emph{Important}",)

    def test_no_original_title(self) -> None:
        result = protect_title(None, "Plain title", latex=True)
        assert result is not None and result.value == "Plain title"

    def test_unbalanced_registry_title_is_withheld(self) -> None:
        assert format_value("title", "Broken } title", original_raw="{X}", latex=False) is None


class TestEncoding:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ('{M\\"uller}', True),
            ("{Erd\\H{o}s}", True),
            ("{Stra\\ss e}", True),
            ("{Muller}", False),
            ("{\\emph{x}}", False),
            (None, False),
        ],
    )
    def test_accent_macros(self, raw: str | None, expected: bool) -> None:
        assert has_accent_macros(raw) is expected

    def test_needs_latex(self) -> None:
        assert needs_latex('{M\\"uller}', file_ascii=False)
        assert needs_latex("{Muller}", file_ascii=True)
        assert not needs_latex("{Müller}", file_ascii=False)

    def test_non_ascii_encoded_with_braces(self) -> None:
        assert encode_text("Müller and Erdős", latex=True) == 'M{\\"u}ller and Erd{\\H{o}}s'
        assert encode_text("Müller", latex=False) == "Müller"

    def test_specials_escaped_once(self) -> None:
        assert escape_specials("Science & Engineering 100% #1") == "Science \\& Engineering 100\\% \\#1"
        assert escape_specials("A \\& B") == "A \\& B"

    def test_title_segments_encoded_protection_kept_verbatim(self) -> None:
        raw, _ = title("{{\\'E}cole and {DNA}}", "École & dna")
        assert raw == "{{\\'E}cole \\& {DNA}}"

    def test_author_names(self) -> None:
        out = format_value("author", "Müller, Jörg and {ATLAS Collaboration}", original_raw="{X}", latex=True)
        assert out is not None
        assert out.raw == '{M{\\"u}ller, J{\\"o}rg and {ATLAS Collaboration}}'


class TestDelimiters:
    def test_inner_value(self) -> None:
        assert inner_value("{A {B}}") == "A {B}"
        assert inner_value('"A {B}"') == "A {B}"
        assert inner_value("tpami") is None
        assert inner_value('"A" # tpami') is None
        assert inner_value("{A} # {B}") is None
        assert inner_value(None) is None

    def test_delimit_styles(self) -> None:
        assert delimit("2017", "bare") == "2017"
        assert delimit("2017a", "bare") == "{2017a}"
        assert delimit("Nature", "quote") == '"Nature"'
        assert delimit('M{\\"u}ller', "quote") == '{M{\\"u}ller}'
        assert delimit("a}b{") is None

    def test_values_follow_the_original_delimiter(self) -> None:
        bare = format_value("year", "2017", original_raw="2016", delimiter="bare")
        quoted = format_value("journal", "Nature", original_raw='"Natur"', delimiter="quote")
        braced = format_value("pages", "1137--1149", original_raw="{1--2}", delimiter="brace")
        added = format_value("volume", "39")
        assert bare is not None and bare.raw == "2017"
        assert quoted is not None and quoted.raw == '"Nature"'
        assert braced is not None and braced.raw == "{1137--1149}"
        assert added is not None and added.raw == "{39}"

    def test_verbatim_fields_are_not_encoded(self) -> None:
        out = format_value("doi", "10.1000/a_b%c", latex=True)
        assert out is not None and out.raw == "{10.1000/a_b%c}"

    def test_entry_type(self) -> None:
        out = format_value("@type", "inproceedings")
        assert out is not None and out.raw == "inproceedings"
        assert format_value("@type", "in proceedings") is None

    def test_empty_value(self) -> None:
        assert format_value("volume", "  ") is None

    def test_balanced(self) -> None:
        assert balanced("{a{b}c}")
        assert balanced("\\{")
        assert not balanced("}{")


class TestNames:
    def test_organisation_name_is_braced(self) -> None:
        out = format_value("author", "The Editors of The Lancet", latex=False)
        assert out is not None and out.raw == "{{The Editors of The Lancet}}"

    def test_person_names_and_markers_are_kept(self) -> None:
        assert protect_names("He, Kaiming and {ATLAS Collaboration} and others and Plato") == (
            "He, Kaiming and {ATLAS Collaboration} and others and Plato"
        )


@pytest.mark.parametrize(
    ("text", "raw"),
    [
        (
            "Rank_k approximations with x^2 and ~ and $5",
            r"{Rank\_k approximations with x\textasciicircum{}2 and \textasciitilde{} and \$5}",
        ),
        ("Bounds for $O(n^2)$ sorting", "{Bounds for $O(n^2)$ sorting}"),
        ("Price $5 and $O(n)$", r"{Price \$5 and \$O(n)\$}"),
        (r"Already \_ escaped", r"{Already \_ escaped}"),
    ],
)
def test_text_mode_specials_are_escaped_outside_math(text: str, raw: str) -> None:
    out = format_value("title", text, original_raw="{Rank_k approximations}", latex=True)
    assert out is not None and out.raw == raw
    venue = format_value("journal", text, original_raw="{X}")
    assert venue is not None and venue.raw == raw


@pytest.mark.parametrize("markup", [r"{\em Drosophila}", r"\emph{Drosophila}", r"\textit{Drosophila}"])
def test_dropped_font_markup_is_reported(markup: str) -> None:
    out = format_value("title", "Learning with Drosophila", original_raw="{Learning with " + markup + "}")
    assert out is not None
    assert out.raw == "{Learning with Drosophila}"
    assert out.dropped == (markup,)
