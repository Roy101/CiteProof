# Unicode look-alike characters (dashes, quotes, full-width forms) are the subject matter here.
# ruff: noqa: RUF001
"""Unit tests for ``core.normalize.titles`` (VERIFICATION_PROTOCOL.md 8.1 and 14.5)."""

from __future__ import annotations

import pytest

from citeproof.core.normalize.latex import DECODE
from citeproof.core.normalize.titles import (
    MARKUP_STRIP,
    SEARCH_MAX_LENGTH,
    TITLE_KEY,
    TITLE_SEARCH,
    TitleSource,
    fold_key,
    main_title,
    normalize_title,
    notice_kind,
    protected_tokens,
    strip_markup,
    strip_stamps,
    title_key,
    title_search_form,
)

PLAIN = TitleSource.PLAIN
MARKUP = TitleSource.MARKUP


def test_note11_examples() -> None:
    # docs/research/11 section 1.2, measured output
    assert (
        title_key(r"The {\em Effect} of $\alpha$-decay on \textbf{X} \& Y")
        == "the effect of alpha decay on x y"
    )
    assert title_key("ﬁne-tuning ２０２０ Straße") == "fine tuning 2020 strasse"


def test_note11_real_pairs_normalize_equal() -> None:
    # docs/research/11 section 1.3 rows 1-3: braces, accents and case normalize to equality
    assert title_key(r"{BERT}: Pre-training of Deep Bidirectional Transformers") == title_key(
        "BERT: pre-training of deep bidirectional transformers", PLAIN
    )
    assert title_key(r"A Study of G{\"o}del's Theorems") == title_key("A study of Gödel’s theorems", PLAIN)
    assert title_key(r"A Study of G{\"o}del's Theorems") == "a study of godel s theorems"
    # DBLP titles end with a period
    assert title_key("Attention is All you Need.", PLAIN) == title_key("Attention Is All You Need", PLAIN)


def test_key_keeps_stopwords_and_scripts() -> None:
    assert title_key("Attention Is All You Need", PLAIN) == "attention is all you need"
    assert title_key("深層学習の研究", PLAIN) == "深層学習の研究"
    assert title_key("한국어 연구", PLAIN) == "한국어 연구"


def test_key_hyphens_slashes_punctuation() -> None:
    assert title_key("Input/Output – Self-Attention: (A) “note”!", PLAIN) == (
        "input output self attention a note"
    )


def test_stamps_vp_8_1_step2() -> None:
    assert strip_stamps("RETRACTED: Deep learning") == ("Deep learning", ("retracted",))
    assert strip_stamps("Retracted Article: X") == ("X", ("retracted article",))
    assert strip_stamps("WITHDRAWN — Y") == ("Y", ("withdrawn",))
    assert strip_stamps("Notice of Retraction\nZ") == ("Z", ("notice of retraction",))
    # every leading stamp is stripped, so the key of a key is the key
    assert strip_stamps("RETRACTED: RETRACTED: X") == ("X", ("retracted", "retracted"))
    # word boundary and non-empty remainder
    assert strip_stamps("Retractedness of claims") == ("Retractedness of claims", ())
    assert strip_stamps("Withdrawn") == ("Withdrawn", ())
    result = normalize_title("RETRACTED ARTICLE: Deep learning")
    assert result.key == "deep learning"
    assert result.search == "Deep learning"
    assert result.stamps == ("retracted article",)
    assert result.decoded == "RETRACTED ARTICLE: Deep learning"
    # on the key, stamps behind punctuation or in full-width letters are found as well
    hidden = normalize_title(": RETRACTED: X", PLAIN)
    assert (hidden.key, hidden.stamps, hidden.search) == ("x", ("retracted",), ": RETRACTED: X")
    wide = normalize_title("\uff32\uff25\uff34\uff32\uff21\uff23\uff34\uff25\uff24: Y", PLAIN)
    assert (wide.key, wide.stamps) == ("y", ("retracted",))
    assert normalize_title("Withdrawn", PLAIN).key == "withdrawn"


def test_notice_grammar() -> None:
    assert notice_kind(title_key("Erratum: On the X", PLAIN)) == "erratum"
    assert notice_kind(title_key("Correction to: A study", PLAIN)) == "correction to"
    assert notice_kind(title_key("Retraction Note: Something", PLAIN)) == "retraction note"
    assert notice_kind(title_key("Expression of Concern: Y", PLAIN)) == "expression of concern"
    assert notice_kind(title_key("Corrigenda in mathematics", PLAIN)) is None
    assert notice_kind(title_key("A correction", PLAIN)) is None
    # a retracted article is not mistaken for its notice
    assert notice_kind(title_key("RETRACTED: Correctional facilities", PLAIN)) is None


def test_markup_source() -> None:
    raw = "Deep <i>learning</i> of H<sub>2</sub>O &amp; <scp>dna</scp>"
    assert strip_markup(raw) == "Deep learning of H2O & dna"
    assert strip_markup("x &lt; y and z &gt; w") == "x < y and z > w"  # not tags
    assert strip_markup('<mml:math><mml:mi mathvariant="normal">α</mml:mi></mml:math>-decay') == ("α-decay")
    result = normalize_title(raw, MARKUP)
    assert result.key == "deep learning of h2o dna"
    assert result.key_transforms == (MARKUP_STRIP, TITLE_KEY)
    assert result.search_transforms == (MARKUP_STRIP, TITLE_SEARCH)


def test_latex_transforms_and_unknown_macros() -> None:
    result = normalize_title(r"\foo{Deep} Learning")
    assert result.key == "deep learning"
    assert result.key_transforms == (DECODE, TITLE_KEY)
    assert result.unknown_macros == ("foo",)
    assert result.reasons == ("unknown_macro_dropped",)


def test_search_form() -> None:
    assert title_search_form("The {DNA}  of\n {B}ayes") == "The DNA of Bayes"
    assert title_search_form("Cats AND dogs OR NOT", PLAIN, lowercase_boolean_operators=True) == (
        "Cats and dogs or not"
    )
    assert title_search_form("Cats AND dogs", PLAIN) == "Cats AND dogs"
    assert title_search_form("a\x00b​c  d", PLAIN) == "abc d"


def test_search_form_truncation() -> None:
    words = " ".join(["word"] * 200)  # 999 characters
    out = title_search_form(words, PLAIN)
    assert len(out) <= SEARCH_MAX_LENGTH
    assert out.endswith("word")
    assert words.startswith(out)
    assert title_search_form("x" * 600, PLAIN) == "x" * 512
    exact = ("abcd " * 103)[:512]  # boundary falls inside a word
    assert len(title_search_form(exact + "zz", PLAIN)) < 512
    assert title_search_form("ab cd", PLAIN, max_length=4) == "ab"
    assert title_search_form("ab cd", PLAIN, max_length=2) == "ab"


def test_main_title() -> None:
    assert main_title("BERT: Pre-training of deep: transformers") == "BERT"
    assert main_title("No colon here ") == "No colon here"


def test_fold_key_is_steps_3_to_6() -> None:
    assert fold_key("İstanbul ǰ Gödel") == "istanbul j godel"


def test_protected_tokens_vp_14_5() -> None:
    prot = protected_tokens(r"The {DNA} of {B}ayesian M{\"u}ller")
    assert not prot.whole_braced
    assert [(t.raw, t.text, t.key) for t in prot.tokens] == [("{DNA}", "DNA", "dna"), ("{B}", "B", "b")]
    assert [(t.start, t.end) for t in prot.tokens] == [(4, 9), (13, 16)]

    prot = protected_tokens(r"{BERT}: Pre-training with {ImageNet} and {G}aussian \emph{noise}")
    assert [t.raw for t in prot.tokens] == ["{BERT}", "{ImageNet}", "{G}"]

    whole = protected_tokens(r"{{BERT}: The {DNA} of \textbf{x}}")
    assert whole.whole_braced
    assert [t.raw for t in whole.tokens] == ["{BERT}", "{DNA}"]
    assert protected_tokens(r"{Fully protected}").whole_braced
    assert protected_tokens(r"{Fully protected}").tokens == ()

    assert protected_tokens(r"{\"O}ber {} { } x").tokens == ()
    decoded = protected_tokens(r"{M{\"u}ller}-type {$\alpha$}")
    assert [(t.text, t.key) for t in decoded.tokens] == [("Müller", "muller"), ("$\\alpha$", "alpha")]


@pytest.mark.parametrize("raw", ["", "{", "}", "{{", "{a", "\\", "$", "{$}"])
def test_protected_tokens_never_raise(raw: str) -> None:
    protected_tokens(raw)
    normalize_title(raw)


@pytest.mark.parametrize(
    ("bib", "registry"),
    [
        (r"$\alpha$-helix packing", "α-helix packing"),
        (r"The {$\mathcal{O}(n)$} bound", "The O(n) bound"),
        (r"Spectra of $\mathbb{R}^n$", "Spectra of ℝⁿ"),
        (r"{H$_2$O} ice", "H₂O ice"),
        (r"$\mathrm{H}_2\mathrm{O}$ ice", "H<sub>2</sub>O ice"),
        (r"$\Gamma$-convergence", "Γ-convergence"),
        (r"$\mu$-opioid receptors", "µ-opioid receptors"),
        (r"Costs of \$5 and \$10", "Costs of $5 and $10"),
    ],
)
def test_math_in_a_bib_title_keys_like_the_registry_rendering(bib: str, registry: str) -> None:
    assert title_key(bib) == normalize_title(registry, MARKUP).key


def test_greek_words_are_not_spelled_out() -> None:
    assert title_key("Ελληνική γλώσσα", PLAIN) == "ελληνικη γλωσσα"
    assert title_key(r"$\alpha\beta$ test") == title_key("αβ test", PLAIN) == "αβ test"


@pytest.mark.parametrize("mark", ["​", "‌", "‍", "⁠", "﻿", "­"])
def test_invisible_format_characters_are_deleted(mark: str) -> None:
    assert fold_key(f"x{mark}y z") == fold_key("xy z") == "xy z"


def test_ampersand_and_the_word_and_are_one_word_for_equality_only() -> None:
    from citeproof.core.normalize.titles import and_key

    amp, word = title_key("Rivers & reservoirs", PLAIN), title_key("Rivers and Reservoirs", PLAIN)
    assert amp != word  # the key itself is unchanged (normalize.title_key@1)
    assert and_key(amp) == and_key(word)  # normalize.title_and@1
    assert and_key(title_key("Sand dunes of the Andes", PLAIN)) == "sand dunes of the andes"


def test_bib_title_comparator_treats_ampersand_and_and_alike_in_both_directions() -> None:
    from citeproof.core.rules.checks.metadata import titles_equal

    latex = TitleSource.LATEX
    assert titles_equal(
        "Rivers and reservoirs: Sediment budgets", latex, "Rivers &amp; reservoirs: sediment budgets"
    )
    assert titles_equal(
        r"Rivers \& reservoirs: Sediment budgets", latex, "Rivers and reservoirs: sediment budgets"
    )
    # another word is still a difference
    assert not titles_equal("Rivers or reservoirs", latex, "Rivers and reservoirs")
