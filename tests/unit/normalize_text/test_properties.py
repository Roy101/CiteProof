"""Property tests (acceptance criteria): idempotence, NFC output, no exception on arbitrary
Unicode (including lone surrogates from ``surrogateescape`` decoding)."""

from __future__ import annotations

import unicodedata
from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from citeproof.core.normalize import latex, text, titles

pytestmark = pytest.mark.property

#: Arbitrary code points, surrogates (category Cs) included.
any_unicode = st.text(st.characters(exclude_categories=()), max_size=80)
#: Undecodable bytes carried as lone surrogates.
surrogate_escaped = st.binary(max_size=60).map(lambda b: b.decode("utf-8", "surrogateescape"))
#: Text dense in LaTeX syntax, Unicode edge cases and whitespace.
latexish = st.lists(
    st.sampled_from(
        [
            *list("\\{}$%&~^_#'`\"-[]:/. \n\taAbZ09"),
            "\\url",
            "\\emph",
            "\\'",
            '\\"',
            "\\c",
            "\\TeX",
            "--",
            "``",
            "''",
            "\\href",
            "\\verb",
            "é",
            "é",
            "İ",
            "ǰ",
            "ﬁ",
            "ß",
            "\xa0",
            "\xad",
            "한",
            "Å",
            "\ue000",
            "\ue001",
            "RETRACTED: ",
            "withdrawn ",
            "<i>",
            "</i>",
            "&amp;",
            "�",
        ]
    ),
    max_size=40,
).map("".join)

inputs = st.one_of(any_unicode, surrogate_escaped, latexish)

NORMALIZERS: list[Callable[[str], str]] = [
    text.nfc,
    text.nfkc,
    text.collapse_whitespace,
    text.remove_control,
    text.fold_dashes,
    text.fold_quotes,
    text.expand_ligatures,
    text.strip_diacritics,
    text.casefold,
    text.ascii_fold,
    text.clean,
    text.rule_casefold,
    text.rule_nfkc_casefold,
    text.rule_ascii_fold,
    latex.strip_braces,
    titles.fold_key,
    titles.main_title,
    lambda s: titles.title_key(s, titles.TitleSource.PLAIN),
    lambda s: titles.title_search_form(s, titles.TitleSource.PLAIN),
    lambda s: titles.title_search_form(s, titles.TitleSource.PLAIN, lowercase_boolean_operators=True),
]
IDS = [getattr(fn, "__name__", "lambda") + f"#{n}" for n, fn in enumerate(NORMALIZERS)]


def _encodable(value: str) -> None:
    value.encode("utf-8")  # no lone surrogates survive


@given(value=inputs)
def test_scrub_surrogates_idempotent_and_encodable(value: str) -> None:
    once = text.scrub_surrogates(value)
    assert text.scrub_surrogates(once) == once
    assert len(once) == len(value)
    _encodable(once)


@pytest.mark.parametrize("fn", NORMALIZERS, ids=IDS)
@given(value=inputs)
def test_normalizer_idempotent_nfc_total(fn: Callable[[str], str], value: str) -> None:
    once = fn(value)
    assert fn(once) == once
    assert unicodedata.is_normalized("NFC", once)
    _encodable(once)


@given(value=inputs)
def test_decoders_total_and_nfc(value: str) -> None:
    for profile in latex.LatexProfile:
        result = latex.decode_latex(value, profile=profile)
        assert unicodedata.is_normalized("NFC", result.text)
        assert result.text == text.collapse_whitespace(result.text)
        assert list(result.unknown_macros) == sorted(set(result.unknown_macros))
        assert bool(result.reasons) == bool(result.unknown_macros)
        _encodable(result.text)
    for field in ("doi", "title"):
        _encodable(latex.decode_field(field, value).text)
    latex.unknown_macros(value)
    latex.brace_groups(value)
    latex.nesting_depth(value)
    latex.outer_group_span(value)
    _encodable(latex.encode_non_ascii(value))


@given(value=inputs)
def test_decoding_is_deterministic(value: str) -> None:
    assert latex.decode_latex(value) == latex.decode_latex(value)
    assert titles.normalize_title(value) == titles.normalize_title(value)


@given(value=inputs, source=st.sampled_from(list(titles.TitleSource)))
def test_title_forms_are_fixed_points(value: str, source: titles.TitleSource) -> None:
    result = titles.normalize_title(value, source)
    for form in (result.key, result.search):
        assert unicodedata.is_normalized("NFC", form)
        _encodable(form)
    # the key of a key (read as plain text or as LaTeX) is the key
    assert titles.title_key(result.key, titles.TitleSource.PLAIN) == result.key
    assert titles.title_key(result.key, titles.TitleSource.LATEX) == result.key
    # the search form is stable under the plain search normalizer
    assert titles.title_search_form(result.search, titles.TitleSource.PLAIN) == result.search
    assert len(result.search) <= titles.SEARCH_MAX_LENGTH


@given(value=inputs)
def test_protected_tokens_total_and_consistent(value: str) -> None:
    prot = titles.protected_tokens(value)
    scrubbed = text.scrub_surrogates(value)
    previous_end = -1
    for token in prot.tokens:
        assert scrubbed[token.start : token.end] == token.raw
        assert token.raw.startswith("{")
        assert token.raw.endswith("}")
        assert token.start >= previous_end
        previous_end = token.end
        assert titles.fold_key(token.key) == token.key


@given(value=st.text(st.characters(exclude_categories=("Cs",)), max_size=40))
def test_strip_braces_removes_only_unescaped_braces(value: str) -> None:
    out = latex.strip_braces(value)
    assert out.count("{") <= value.count("\\{") + value.count("\\\\{")
