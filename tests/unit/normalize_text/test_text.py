# Unicode look-alike characters (dashes, quotes, full-width forms) are the subject matter here.
# ruff: noqa: RUF001
"""Unit tests for ``core.normalize.text`` (Unicode normalization primitives)."""

from __future__ import annotations

import re
import unicodedata

import pytest

from citeproof.core.normalize import latex, text, titles
from citeproof.core.normalize.text import (
    apply,
    ascii_fold,
    casefold,
    clean,
    collapse_whitespace,
    expand_ligatures,
    fixpoint,
    fold_dashes,
    fold_quotes,
    nfc,
    nfkc,
    remove_control,
    rule_ascii_fold,
    rule_casefold,
    rule_nfkc_casefold,
    scrub_surrogates,
    strip_diacritics,
)
from citeproof.core.refparse.reasons import REASONS

TRANSFORM_ID_RE = re.compile(r"^[a-z][a-z_]*(\.[a-z][a-z_]*)+@[1-9][0-9]*$")


def test_nfc_composes() -> None:
    assert nfc("é") == "é"
    assert nfc("Å") == "Å"  # Angstrom sign -> A ring (canonical)


def test_nfkc_compatibility() -> None:
    assert nfkc("ﬁne ２０２０") == "fine 2020"
    assert nfkc("a b") == "a b"


def test_scrub_surrogates() -> None:
    raw = b"caf\xe9 ok".decode("utf-8", "surrogateescape")
    assert "\udce9" in raw
    assert scrub_surrogates(raw) == "caf� ok"
    assert scrub_surrogates("plain") == "plain"
    # every normalizer accepts surrogate-escaped input and returns encodable text
    for fn in (nfc, nfkc, collapse_whitespace, casefold, ascii_fold, clean, strip_diacritics):
        fn(raw).encode("utf-8")


def test_collapse_whitespace() -> None:
    assert collapse_whitespace("  a\t\tb\n c   ") == "a b c"
    assert collapse_whitespace("") == ""


def test_remove_control_and_invisible() -> None:
    assert remove_control("a­b​c﻿d\x07e") == "abcde"
    assert remove_control("a\tb\nc") == "a\tb\nc"  # whitespace controls are kept
    assert remove_control("‍") == "‍"  # ZWJ is meaningful in several scripts


def test_fold_dashes() -> None:
    assert fold_dashes("12–15 — x−y ‐") == "12-15 - x-y -"


def test_fold_quotes_note09() -> None:
    assert fold_quotes("“Workshop”") == '"Workshop"'
    assert fold_quotes("O’Brien ‘x’") == "O'Brien 'x'"
    assert fold_quotes("``quoted''") == '"quoted"'
    assert fold_quotes("«guillemets»") == '"guillemets"'


def test_expand_ligatures() -> None:
    assert expand_ligatures("ﬁrst ﬀect ﬃx ĳ") == "first ffect ffix ij"


def test_strip_diacritics_note09_table() -> None:
    assert strip_diacritics("Łódź Gödel Erdős") == "Lodz Godel Erdos"
    assert strip_diacritics("øster ås ß æ œ ı þ") == "oster as ss ae oe i th"
    # no romanization of other scripts
    assert strip_diacritics("中文") == "中文"
    # Hangul stays composed (NFC), although NFKD decomposes it internally
    assert strip_diacritics("한국") == "한국"


def test_casefold() -> None:
    assert casefold("Straße") == "strasse"
    assert casefold("ﬁ") == "fi"
    assert casefold("İ") == casefold(casefold("İ"))


def test_ascii_fold_note06_examples() -> None:
    # docs/research/06 section 6: pylatexenc + anyascii, verified live
    assert ascii_fold(latex.latex_to_text(r"M{\"u}ller")) == "Muller"
    assert ascii_fold(latex.latex_to_text(r"Erd\H{o}s")) == "Erdos"
    assert latex.latex_to_text(r"{\o}stergaard") == "østergaard"
    assert ascii_fold("østergaard") == "ostergaard"
    assert ascii_fold(latex.latex_to_text(r"$\alpha$", profile=latex.LatexProfile.RENDERED)) == "a"
    assert ascii_fold("Łódź") == "Lodz"
    # NFC and NFD inputs fold to the same value
    assert ascii_fold("Müller") == ascii_fold("Müller") == "Muller"


def test_clean() -> None:
    assert clean("  The­ DNA​  of\nX ") == "The DNA of X"
    assert clean("Große") == "Große"  # nothing but cleanup


def test_rule_normalizations_rule_spec_3_5() -> None:
    assert rule_casefold("  IEEE   Trans. ") == "ieee trans."
    assert rule_casefold("ＩＥＥＥ") == "ｉｅｅｅ"  # no NFKC
    assert rule_nfkc_casefold("ＩＥＥＥ  X") == "ieee x"
    assert rule_ascii_fold("  Müller Łódź ") == "muller lodz"


def test_fixpoint_stops() -> None:
    assert fixpoint(lambda s: s[:-1] if s else s, "abc") == ""
    assert fixpoint(lambda s: s + "x", "") == "x" * 8  # bounded


def test_apply_records_transform_ids() -> None:
    value, ids = apply(" Straße  X ", (text.NFKC, text.CASEFOLD, text.COLLAPSE_WHITESPACE))
    assert value == "strasse x"
    assert ids == ("normalize.nfkc@1", "normalize.casefold@1", "normalize.whitespace@1")
    with pytest.raises(KeyError):
        apply("x", ("normalize.nope@1",))


@pytest.mark.parametrize("module", [text, latex, titles])
def test_transform_ids_are_versioned(module: object) -> None:
    ids = module.TRANSFORM_IDS  # type: ignore[attr-defined]
    assert ids == tuple(sorted(set(ids)))
    for tid in ids:
        assert TRANSFORM_ID_RE.match(tid), tid


def test_transform_ids_unique_across_modules() -> None:
    all_ids = text.TRANSFORM_IDS + latex.TRANSFORM_IDS + titles.TRANSFORM_IDS
    assert len(all_ids) == len(set(all_ids))
    assert latex.DECODE == "latex.decode@1"  # the id named in ARCHITECTURE.md section 13
    assert titles.TITLE_KEY == "normalize.title_key@1"  # VERIFICATION_PROTOCOL.md 8.1
    assert titles.TITLE_SEARCH == "normalize.title_search@1"


def test_reason_code_registered() -> None:
    assert "unknown_macro_dropped" in REASONS


def test_outputs_are_nfc_on_samples() -> None:
    samples = ["Müller", "ẛ̣", "İstanbul", "ǰ", "ﬁ́"]
    for fn in (nfc, nfkc, collapse_whitespace, casefold, strip_diacritics, ascii_fold, clean):
        for sample in samples:
            assert unicodedata.is_normalized("NFC", fn(sample)), (fn.__name__, sample)
