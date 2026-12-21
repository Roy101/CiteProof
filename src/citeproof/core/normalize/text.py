# Unicode look-alike characters (dashes, quotes, full-width forms) are the subject matter here.
# ruff: noqa: RUF001
"""Unicode text normalization: NFC/NFKC, whitespace collapse, quote/dash folding, casefold,
anyascii ASCII folding, ligature expansion tables.

Every public normalizer here is a pure ``str -> str`` function. Each one:

* never raises, whatever the input (lone surrogates from ``surrogateescape`` decoding are
  replaced by U+FFFD first, see :func:`scrub_surrogates`);
* returns NFC text (:func:`nfkc` and the folds return NFKC text, which is also NFC), except
  :func:`scrub_surrogates`, which only replaces lone surrogates;
* is idempotent: ``f(f(x)) == f(x)``.

Each normalizer has a versioned transform id (``normalize.<name>@<n>``) in
:data:`TRANSFORM_IDS`, which callers record in ``Provenance.transforms``. A change in the
behaviour of a transform bumps its version.

Sources: docs/research/09 section 4.5 (dash and quote tables, non-decomposable letters),
docs/research/06 section 6 (anyascii instead of the GPL unidecode, ADR-017), RULE_SPECIFICATION.md
section 3.5 (the ``casefold``, ``nfkc_casefold`` and ``ascii_fold`` rule normalizations).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Final

from anyascii import anyascii

__all__ = [
    "ASCII_FOLD",
    "CASEFOLD",
    "COLLAPSE_WHITESPACE",
    "DASH_CHARS",
    "EXPAND_LIGATURES",
    "FOLD_DASHES",
    "FOLD_QUOTES",
    "INVISIBLE_CHARS",
    "LIGATURES",
    "NFC",
    "NFKC",
    "NON_DECOMPOSABLE",
    "REMOVE_CONTROL",
    "RULE_ASCII_FOLD",
    "RULE_CASEFOLD",
    "RULE_NFKC_CASEFOLD",
    "SCRUB_SURROGATES",
    "STRIP_DIACRITICS",
    "TRANSFORM_IDS",
    "apply",
    "ascii_fold",
    "casefold",
    "clean",
    "collapse_whitespace",
    "expand_ligatures",
    "fixpoint",
    "fold_dashes",
    "fold_quotes",
    "nfc",
    "nfkc",
    "remove_control",
    "rule_ascii_fold",
    "rule_casefold",
    "rule_nfkc_casefold",
    "scrub_surrogates",
    "strip_diacritics",
]

# -- transform ids ---------------------------------------------------------------------------

SCRUB_SURROGATES: Final = "normalize.surrogates@1"
NFC: Final = "normalize.nfc@1"
NFKC: Final = "normalize.nfkc@1"
COLLAPSE_WHITESPACE: Final = "normalize.whitespace@1"
REMOVE_CONTROL: Final = "normalize.control@1"
FOLD_DASHES: Final = "normalize.dashes@1"
FOLD_QUOTES: Final = "normalize.quotes@1"
EXPAND_LIGATURES: Final = "normalize.ligatures@1"
STRIP_DIACRITICS: Final = "normalize.diacritics@1"
CASEFOLD: Final = "normalize.casefold@1"
ASCII_FOLD: Final = "normalize.ascii_fold@1"
CLEAN: Final = "normalize.clean@1"
RULE_CASEFOLD: Final = "normalize.rule_casefold@1"
RULE_NFKC_CASEFOLD: Final = "normalize.rule_nfkc_casefold@1"
RULE_ASCII_FOLD: Final = "normalize.rule_ascii_fold@1"

# -- tables ----------------------------------------------------------------------------------

#: Hyphens, dashes and minus signs folded to ASCII ``-`` (docs/research/09 section 4.5, plus the
#: small/full-width hyphen-minus forms that NFKC leaves alone or maps to U+2010).
DASH_CHARS: Final = "‐‑‒–—―−⁃﹘﹣－"
_DASH_TABLE: Final = dict.fromkeys(map(ord, DASH_CHARS), "-")

#: Single and double quotation marks folded to ASCII ``'`` and ``"`` (docs/research/09 section 4.5).
_SINGLE_QUOTES: Final = "‘’‚‛′´`"
_DOUBLE_QUOTES: Final = "“”„‟″«»"
_QUOTE_TABLE: Final = {
    **dict.fromkeys(map(ord, _SINGLE_QUOTES), "'"),
    **dict.fromkeys(map(ord, _DOUBLE_QUOTES), '"'),
}

#: Typographic ligatures expanded to their letters. NFKC does the same for these code
#: points; the table makes the expansion explicit for the strict (non-NFKC) paths.
LIGATURES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "ﬀ": "ff",
        "ﬁ": "fi",
        "ﬂ": "fl",
        "ﬃ": "ffi",
        "ﬄ": "ffl",
        "ﬅ": "st",
        "ﬆ": "st",
        "Ĳ": "IJ",
        "ĳ": "ij",
    }
)
_LIGATURE_TABLE: Final = str.maketrans(dict(LIGATURES))

#: Letters with no canonical decomposition, folded explicitly before diacritic stripping
#: (docs/research/09 section 4.5). NFKD would leave them unchanged.
NON_DECOMPOSABLE: Final[Mapping[str, str]] = MappingProxyType(
    {
        "ł": "l",
        "Ł": "L",
        "ø": "o",
        "Ø": "O",
        "đ": "d",
        "Đ": "D",
        "ß": "ss",
        "ẞ": "SS",
        "æ": "ae",
        "Æ": "AE",
        "œ": "oe",
        "Œ": "OE",
        "ı": "i",
        "þ": "th",
        "Þ": "TH",
        "ð": "d",
        "Ð": "D",
        "ħ": "h",
        "Ħ": "H",
    }
)
_NON_DECOMPOSABLE_TABLE: Final = str.maketrans(dict(NON_DECOMPOSABLE))

#: Invisible format characters removed for comparison: soft hyphen, zero-width space and
#: word joiner, BOM, Mongolian vowel separator, bidirectional marks and embeddings.
#: ZWJ/ZWNJ are kept: they change the meaning of text in several scripts.
INVISIBLE_CHARS: Final = "­᠎​‎‏‪‫‬‭‮⁠⁦⁧⁨⁩﻿"
_INVISIBLE_TABLE: Final = dict.fromkeys(map(ord, INVISIBLE_CHARS))

_REPLACEMENT_CHAR: Final = "�"
_FIXPOINT_LIMIT: Final = 8


# -- primitives ------------------------------------------------------------------------------


def fixpoint(fn: Callable[[str], str], text: str) -> str:
    """Apply ``fn`` until the value stops changing (at most 8 rounds).

    Some Unicode operations are not closed under composition: ``casefold()`` can produce
    combining marks or non-NFC sequences that a later NFC/NFKD step changes again (for
    example U+01F0 and U+0130). Iterating to the fixed point makes a pipeline idempotent.
    On ordinary text the first round is already stable, so the result equals a single pass.
    """
    for _ in range(_FIXPOINT_LIMIT):
        nxt = fn(text)
        if nxt == text:
            return nxt
        text = nxt
    return text


def scrub_surrogates(text: str) -> str:
    """Replace lone surrogate code points (U+D800-U+DFFF) with U+FFFD.

    Python strings decoded with ``errors='surrogateescape'`` carry undecodable bytes as lone
    surrogates. They cannot be encoded to UTF-8 and have no meaning as text.
    """
    # Fast exact paths: ASCII has no surrogates, and strict UTF-8 encoding fails exactly
    # when a lone surrogate is present.
    if text.isascii():
        return text
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        pass
    else:
        return text
    return "".join(_REPLACEMENT_CHAR if "\ud800" <= ch <= "\udfff" else ch for ch in text)


def nfc(text: str) -> str:
    """Unicode NFC (canonical composition)."""
    return unicodedata.normalize("NFC", scrub_surrogates(text))


def nfkc(text: str) -> str:
    """Unicode NFKC: compatibility composition (ligatures, full-width forms, NBSP -> space)."""
    return unicodedata.normalize("NFKC", scrub_surrogates(text))


def collapse_whitespace(text: str) -> str:
    """Collapse every run of Unicode whitespace (including NBSP and line breaks) to one
    space and strip both ends. Result is NFC."""
    return " ".join(nfc(text).split())


def remove_control(text: str) -> str:
    """Remove control characters (category Cc other than whitespace) and the invisible
    format characters of :data:`INVISIBLE_CHARS`. Whitespace controls (tab, newline, ...)
    are kept; :func:`collapse_whitespace` handles them."""
    text = nfc(text).translate(_INVISIBLE_TABLE)
    if all(ch.isspace() or unicodedata.category(ch) != "Cc" for ch in text):
        return text
    return nfc("".join(ch for ch in text if ch.isspace() or unicodedata.category(ch) != "Cc"))


def fold_dashes(text: str) -> str:
    """Map hyphens, dashes and minus signs (:data:`DASH_CHARS`) to ASCII ``-``."""
    return nfc(text).translate(_DASH_TABLE)


def fold_quotes(text: str) -> str:
    """Map typographic quotes to ASCII ``'`` and ``"`` and TeX quote pairs ````` and ``''``
    to ``"`` (docs/research/09 section 4.5)."""
    text = nfc(text).translate(_QUOTE_TABLE)
    # The backtick is folded to "'" above, so a TeX opening `` is now ''.
    while "''" in text:
        text = text.replace("''", '"')
    return text


def expand_ligatures(text: str) -> str:
    """Expand typographic ligatures (:data:`LIGATURES`): ``ﬁ`` -> ``fi``."""
    return nfc(text).translate(_LIGATURE_TABLE)


def _strip_marks(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return unicodedata.normalize("NFC", "".join(ch for ch in decomposed if not unicodedata.combining(ch)))


def strip_diacritics(text: str) -> str:
    """Remove diacritics: fold :data:`NON_DECOMPOSABLE` letters (``ł`` -> ``l``, ``ß`` ->
    ``ss``), then NFKD, drop combining marks and recompose (NFC). Scripts are kept as they
    are (no romanization). Result is NFKC-stable and NFC."""

    def step(value: str) -> str:
        return _strip_marks(value.translate(_NON_DECOMPOSABLE_TABLE))

    return fixpoint(step, scrub_surrogates(text))


def casefold(text: str) -> str:
    """Caseless form: NFKC, ``str.casefold()``, NFKC again (the Unicode NFKC_Casefold
    approximation), iterated to the fixed point."""

    def step(value: str) -> str:
        return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", value).casefold())

    return fixpoint(step, scrub_surrogates(text))


def ascii_fold(text: str) -> str:
    """Transliterate to ASCII with ``anyascii`` (ADR-017; ``Erdős`` -> ``Erdos``,
    ``Łódź`` -> ``Lodz``). The input is NFC-normalized first so the result does not depend on
    the input's normalization form. Non-Latin scripts are romanized; callers that must not
    romanize (CJK family keys) do not use this function."""
    return fixpoint(lambda value: anyascii(nfc(value)), scrub_surrogates(text))


def clean(text: str) -> str:
    """Baseline cleanup for any extracted value: NFC, remove control and invisible
    characters, collapse whitespace. Nothing else is changed (case, diacritics, quotes)."""
    return fixpoint(lambda value: collapse_whitespace(remove_control(value)), scrub_surrogates(text))


# -- rule normalizations (RULE_SPECIFICATION.md section 3.5) --------------------------------


def rule_casefold(text: str) -> str:
    """Rule normalization ``casefold``: ``str.casefold``, whitespace collapsed."""
    return fixpoint(lambda value: collapse_whitespace(value.casefold()), scrub_surrogates(text))


def rule_nfkc_casefold(text: str) -> str:
    """Rule normalization ``nfkc_casefold``: NFKC, casefold, NFKC again, whitespace collapsed."""
    return fixpoint(lambda value: collapse_whitespace(casefold(value)), scrub_surrogates(text))


def rule_ascii_fold(text: str) -> str:
    """Rule normalization ``ascii_fold``: NFKC, then ``anyascii``, casefold, whitespace collapsed."""
    return fixpoint(
        lambda value: collapse_whitespace(anyascii(nfkc(value)).casefold()), scrub_surrogates(text)
    )


# -- registry --------------------------------------------------------------------------------

_FUNCTIONS: Final[Mapping[str, Callable[[str], str]]] = MappingProxyType(
    {
        SCRUB_SURROGATES: scrub_surrogates,
        NFC: nfc,
        NFKC: nfkc,
        COLLAPSE_WHITESPACE: collapse_whitespace,
        REMOVE_CONTROL: remove_control,
        FOLD_DASHES: fold_dashes,
        FOLD_QUOTES: fold_quotes,
        EXPAND_LIGATURES: expand_ligatures,
        STRIP_DIACRITICS: strip_diacritics,
        CASEFOLD: casefold,
        ASCII_FOLD: ascii_fold,
        CLEAN: clean,
        RULE_CASEFOLD: rule_casefold,
        RULE_NFKC_CASEFOLD: rule_nfkc_casefold,
        RULE_ASCII_FOLD: rule_ascii_fold,
    }
)

#: Every transform id defined by this module, sorted.
TRANSFORM_IDS: Final[tuple[str, ...]] = tuple(sorted(_FUNCTIONS))


def apply(text: str, transform_ids: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    """Apply the named transforms in order and return ``(value, transform_ids)``, ready for
    ``Provenance.transforms``. An unknown id is a programming error (``KeyError``)."""
    for tid in transform_ids:
        text = _FUNCTIONS[tid](text)
    return text, tuple(transform_ids)
