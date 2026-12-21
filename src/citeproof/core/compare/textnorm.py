# Unicode look-alike characters (dashes, quotes, full-width forms) are the subject matter here.
# ruff: noqa: RUF002
"""Two comparison levels: strict (NFKC + quote/dash/space folding) for style findings and loose
(+casefold, diacritics, DOI canonicalization) for identity.

Implements the ``normalize()`` of docs/research/09 section 4.5 (order matters, every step
deterministic):

1. NFKC: ligatures ``ﬁ`` -> ``fi``, NBSP (``~``) -> space, full-width forms.
2. Dashes U+2010-U+2015, U+2212 -> ``-``; typographic quotes -> ``'`` / ``"``; TeX quote
   pairs ````` and ``''`` -> ``"``.
3. Optional: join PDF line-end hyphenation ``(\\w)-\\s*\\n\\s*(\\w)`` (only across a line
   break, so ``5998-6008`` survives). A soft hyphen at a line end is treated the same way.
   This is lossy for real compounds broken at a line end, so callers that need it compare
   both variants (``join_hyphenation=False``).
4. Invisible characters (soft hyphen elsewhere, zero-width space, BOM, bidi marks) and
   control characters are removed.
5. Loose only: DOI canonicalization (``https://doi.org/X``, ``http://dx.doi.org/X``,
   ``DOI: X`` -> ``doi:X``), diacritic folding (non-decomposable letters ``ł ø đ ß æ œ ı þ``
   then NFKD minus combining marks), casefold.
6. Whitespace collapsed.

Strict keeps case, diacritics and the DOI's written form, because those are exactly what a
style finding is about. Both levels are idempotent and return NFC text. Deviation from the
note's prototype: a soft hyphen is removed (or joined at a line end) instead of becoming a
visible ``-``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from citeproof.core.normalize.text import (
    casefold,
    collapse_whitespace,
    fixpoint,
    fold_dashes,
    fold_quotes,
    nfkc,
    remove_control,
    scrub_surrogates,
    strip_diacritics,
)

__all__ = [
    "LOOSE",
    "LOOSE_UNJOINED",
    "STRICT",
    "STRICT_UNJOINED",
    "TRANSFORM_IDS",
    "TextLevel",
    "canonicalize_dois",
    "join_hyphenation",
    "loose",
    "normalize",
    "strict",
    "transform_id",
]

STRICT: Final = "compare.textnorm_strict@1"
LOOSE: Final = "compare.textnorm_loose@1"
STRICT_UNJOINED: Final = "compare.textnorm_strict_unjoined@1"
LOOSE_UNJOINED: Final = "compare.textnorm_loose_unjoined@1"

#: Every transform id defined by this module, sorted.
TRANSFORM_IDS: Final[tuple[str, ...]] = tuple(sorted((STRICT, LOOSE, STRICT_UNJOINED, LOOSE_UNJOINED)))


class TextLevel(StrEnum):
    """Comparison level."""

    STRICT = "strict"
    LOOSE = "loose"


_HYPHENATION_RE: Final = re.compile(r"(\w)[-­][^\S\n]*\n\s*(\w)")
_DOI_RE: Final = re.compile(r"(?i)(?:https?://(?:dx\.)?doi\.org/|\bdoi:\s*)(10\.\d{4,9}/\S+)")
_DOUBLE_DOI_RE: Final = re.compile(r"(?i)\bdoi:\s*doi:")


def join_hyphenation(text: str) -> str:
    """Join a word broken by a hyphen (or soft hyphen) at a line break: ``exam-\\nple`` ->
    ``example``. Hyphens not followed by a line break are kept."""
    previous = None
    while previous != text:
        previous = text
        text = _HYPHENATION_RE.sub(r"\1\2", text)
    return text


def canonicalize_dois(text: str) -> str:
    """Rewrite DOI mentions to ``doi:10.xxxx/...`` (resolver URLs, ``DOI:``, ``doi:``). The
    ``10.NNNN/`` registrant form is required, so ``10.1/x`` is left alone."""
    text = _DOI_RE.sub(r"doi:\1", text)
    previous = None
    while previous != text:
        previous = text
        text = _DOUBLE_DOI_RE.sub("doi:", text)
    return text


def _strict_once(text: str, join: bool) -> str:
    text = fold_quotes(fold_dashes(nfkc(text)))
    if join:
        text = join_hyphenation(text)
    return collapse_whitespace(remove_control(text))


def _loose_once(text: str, join: bool) -> str:
    text = canonicalize_dois(_strict_once(text, join))
    return collapse_whitespace(casefold(strip_diacritics(text)))


def strict(text: str, *, join_hyphens: bool = True) -> str:
    """Strict level: NFKC, dash and quote folding, optional hyphenation join, invisible and
    control characters removed, whitespace collapsed. Case and diacritics are kept."""
    return fixpoint(lambda value: _strict_once(value, join_hyphens), scrub_surrogates(text))


def loose(text: str, *, join_hyphens: bool = True) -> str:
    """Loose level: strict, plus DOI canonicalization, diacritic folding and casefold."""
    return fixpoint(lambda value: _loose_once(value, join_hyphens), scrub_surrogates(text))


_LEVELS: Final[Mapping[TextLevel, Callable[..., str]]] = MappingProxyType(
    {TextLevel.STRICT: strict, TextLevel.LOOSE: loose}
)


def normalize(text: str, level: TextLevel = TextLevel.LOOSE, *, join_hyphens: bool = True) -> str:
    """Normalize ``text`` at ``level``."""
    return _LEVELS[level](text, join_hyphens=join_hyphens)


def transform_id(level: TextLevel, *, join_hyphens: bool = True) -> str:
    """The transform id of ``normalize(..., level, join_hyphens=...)``."""
    if level is TextLevel.STRICT:
        return STRICT if join_hyphens else STRICT_UNJOINED
    return LOOSE if join_hyphens else LOOSE_UNJOINED
