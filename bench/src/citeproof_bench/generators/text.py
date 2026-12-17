"""Small deterministic text helpers shared by sourcing and generators.

The title key here is the benchmark's own normalization for grouping pool works (same-title
detection, leakage checks); it is deliberately independent of CiteProof's normalizers, so that
gold is never produced by the system under test.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

from anyascii import anyascii

__all__ = [
    "STOPWORDS",
    "ascii_key",
    "clean_markup",
    "content_tokens",
    "family_key",
    "normalize_space",
    "strip_diacritics",
    "title_key",
]

_TAG: Final = re.compile(r"<[^>]{1,200}>")
_SPACE: Final = re.compile(r"\s+")
_NON_ALNUM: Final = re.compile(r"[^a-z0-9]+")
_DBLP_HOMONYM: Final = re.compile(r"\s+\d{4}$")

STOPWORDS: Final = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "into",
        "is",
        "of",
        "on",
        "or",
        "the",
        "to",
        "via",
        "with",
        "without",
        "using",
        "towards",
        "toward",
    ]
)


def normalize_space(text: str) -> str:
    return _SPACE.sub(" ", text).strip()


def clean_markup(text: str) -> str:
    """Remove XML/HTML tags (JATS ``<i>``, MathML) and collapse whitespace; NFC."""
    return unicodedata.normalize("NFC", normalize_space(_TAG.sub("", text)))


def strip_dblp_homonym(name: str) -> str:
    """``Wei Wang 0001`` -> ``Wei Wang`` (DBLP disambiguation suffix)."""
    return _DBLP_HOMONYM.sub("", name.strip())


def strip_diacritics(text: str) -> str:
    """Remove combining marks (``Müller`` -> ``Muller``); other characters kept."""
    decomposed = unicodedata.normalize("NFD", text)
    return unicodedata.normalize("NFC", "".join(c for c in decomposed if not unicodedata.combining(c)))


def ascii_key(text: str) -> str:
    """Lower-case ASCII letters and digits only (``anyascii`` folding)."""
    return _NON_ALNUM.sub("", anyascii(text).lower())


def title_key(title: str) -> str:
    """Space-joined lower-case ASCII tokens of a title (markup and punctuation dropped)."""
    folded = anyascii(clean_markup(title)).lower()
    return " ".join(t for t in _NON_ALNUM.split(folded) if t)


def content_tokens(title: str) -> list[str]:
    """Title tokens that are not stopwords, in order."""
    return [t for t in title_key(title).split() if t not in STOPWORDS]


def family_key(family: str) -> str:
    return ascii_key(family)
