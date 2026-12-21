# Unicode look-alike characters (dashes, quotes, full-width forms) are the subject matter here.
# ruff: noqa: RUF001, RUF002, RUF003
"""Title normalization for comparison (strip LaTeX/braces, punctuation, case, diacritics, trailing
period) and brace-protected token extraction.

Implements VERIFICATION_PROTOCOL.md section 8.1 (the procedure measured in docs/research/11
section 1.2) and the protected-token map of section 14.5:

* :func:`title_key` (``normalize.title_key@1``): the comparison key. Decode (LaTeX for
  ``.bib``/``.bbl``/``.tex`` values, HTML/JATS markup for provider values), strip leading
  retraction stamps, then :func:`fold_key`: NFKD, drop combining marks, casefold, hyphens
  and ``/`` to spaces, every other punctuation character to a space, whitespace collapsed.
  Stopwords are kept. No romanization: CJK and other scripts stay as they are.
* :func:`title_search_form` (``normalize.title_search@1``): what may be sent to a registry.
  Decoded, stamps stripped, NFC, control characters removed, whitespace collapsed,
  truncated at a token boundary to the ``OutboundQuery`` limit of 512 characters.
* :func:`protected_tokens`: the user's brace-protected groups (``{BERT}``, ``{G}aussian``)
  and whether the whole title is double-braced, recorded before decoding.
* :func:`notice_kind`: the notice grammar (erratum, retraction notice, ...) on a key.

Refinements of the section 8.1 wording, needed for idempotence (the key of a key is the
key):

* every leading stamp is stripped (``RETRACTED: RETRACTED: X`` gives ``x``);
* a stamp word must end at a word boundary and leave a non-empty title (``Retractedness``
  and a title that is only ``Withdrawn`` are kept);
* for the key, stamps are matched on the folded key rather than on the decoded text, so a
  stamp hidden behind leading punctuation, full-width letters or combining marks
  (``: RETRACTED: x``, ``ＲＥＴＲＡＣＴＥＤ: x``) is removed as well, and any separator
  after the stamp word is accepted. The search form uses :data:`STAMP_RE` on the decoded
  text. :attr:`NormalizedTitle.stamps` are the stamps found on the key.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from citeproof.core.normalize.latex import (
    DecodedLatex,
    LatexProfile,
    brace_groups,
    decode_latex,
    latex_to_text,
    outer_group_span,
)
from citeproof.core.normalize.text import clean, collapse_whitespace, fixpoint, nfc, scrub_surrogates

__all__ = [
    "MARKUP_STRIP",
    "NOTICE_RE",
    "SEARCH_MAX_LENGTH",
    "STAMP_RE",
    "TITLE_AND",
    "TITLE_KEY",
    "TITLE_SEARCH",
    "TRANSFORM_IDS",
    "NormalizedTitle",
    "ProtectedToken",
    "TitleProtection",
    "TitleSource",
    "and_key",
    "decode_title",
    "fold_key",
    "main_title",
    "normalize_title",
    "notice_kind",
    "protected_tokens",
    "strip_markup",
    "strip_stamps",
    "title_key",
    "title_search_form",
]

TITLE_KEY: Final = "normalize.title_key@1"
TITLE_SEARCH: Final = "normalize.title_search@1"
TITLE_AND: Final = "normalize.title_and@1"
MARKUP_STRIP: Final = "normalize.markup_strip@1"

#: Every transform id defined by this module, sorted.
TRANSFORM_IDS: Final[tuple[str, ...]] = tuple(sorted((TITLE_KEY, TITLE_SEARCH, MARKUP_STRIP, TITLE_AND)))

#: ``OutboundQuery.title`` max_length.
SEARCH_MAX_LENGTH: Final = 512

#: Leading retraction stamp (VERIFICATION_PROTOCOL.md section 8.1 step 2), with a word
#: boundary after the stamp word.
STAMP_RE: Final = re.compile(
    r"^(retracted(?:\s+article)?|withdrawn|notice\s+of\s+retraction)\b\s*[:.\-–—]?\s*",
    re.IGNORECASE,
)

#: The same stamps on a folded key (punctuation already turned into spaces).
_KEY_STAMP_RE: Final = re.compile(r"^(retracted(?: article)?|withdrawn|notice of retraction) ")

#: Notice grammar on a title key (VERIFICATION_PROTOCOL.md section 8.1).
NOTICE_RE: Final = re.compile(
    r"^(retraction(?:\s+note|\s+notice|\s+of)?|erratum|corrigendum|correction(?:\s+to)?|addendum"
    r"|expression\s+of\s+concern|editorial\s+expression\s+of\s+concern|withdrawal)\b"
)

#: An HTML/XML/JATS/MathML tag: ``<i>``, ``</sub>``, ``<mml:mi mathvariant="x">``, ``<br/>``.
_TAG_RE: Final = re.compile(r"</?[A-Za-z][\w:.\-]*(?:\s[^<>]*)?/?>")
_HYPHEN_SLASH: Final = dict.fromkeys(map(ord, "‐‑‒–—―-/"), " ")
_NON_WORD_RE: Final = re.compile(r"[^\w\s]")
# Format characters that only mark a possible break (soft hyphen, zero-width space/joiners,
# BOM): deleted, not turned into a word break, as identifier normalization does.
_INVISIBLE: Final = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\u2060\ufeff"))
# Sub- and superscript marks of rendered math.
_SCRIPT_MARKS: Final = dict.fromkeys(map(ord, "_^"))
# An inline math segment ($...$ or $$...$$, unescaped). Registries print math as Unicode
# (``α-helix``) where a .bib title or an arXiv record writes ``$\alpha$-helix``.
_MATH_RE: Final = re.compile(r"(?<!\\)(\$\$?)((?:[^$\\]|\\.)+?)(?<!\\)\1")
_BOOLEAN_OPS_RE: Final = re.compile(r"\b(AND|OR|NOT)\b")


class TitleSource(StrEnum):
    """How a title value is encoded."""

    LATEX = "latex"  # .bib / .bbl / .tex values
    MARKUP = "markup"  # provider values (HTML entities, JATS/MathML tags)
    PLAIN = "plain"  # already decoded text (PDF text, keys)


@dataclass(frozen=True, slots=True)
class NormalizedTitle:
    """All forms of one title. ``decoded`` is the decoded text before stamp stripping;
    ``stamps`` are the stripped stamps (casefolded, e.g. ``retracted article``), each a
    ``title_stamp:<stamp>`` flag for the retraction protocol."""

    decoded: str
    key: str
    search: str
    stamps: tuple[str, ...]
    unknown_macros: tuple[str, ...]
    reasons: tuple[str, ...]
    key_transforms: tuple[str, ...]
    search_transforms: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProtectedToken:
    """A brace-protected group of a raw title. ``start``/``end`` index the raw value; ``raw``
    is the group with its braces (``{BERT}``), ``text`` its decoded content and ``key`` the
    folded comparison form used to find it again in a registry title (section 14.5)."""

    start: int
    end: int
    raw: str
    text: str
    key: str


@dataclass(frozen=True, slots=True)
class TitleProtection:
    """The brace protection of a raw title: ``tokens`` in source order, and whether the whole
    value is wrapped in one extra brace pair (``{{...}}`` in the ``.bib`` file)."""

    tokens: tuple[ProtectedToken, ...]
    whole_braced: bool


# -- steps -----------------------------------------------------------------------------------


def strip_markup(text: str) -> str:
    """Provider markup to text: ``html.unescape``, then remove tags, keeping their text
    content (``H<sub>2</sub>O`` -> ``H2O``). A ``<`` that does not start a tag is kept."""
    return nfc(_TAG_RE.sub("", html.unescape(scrub_surrogates(text))))


def decode_title(raw: str, source: TitleSource = TitleSource.LATEX) -> DecodedLatex:
    """Step 1 of section 8.1: decode a title according to its source."""
    if source is TitleSource.LATEX:
        return decode_latex(raw, profile=LatexProfile.FIELD)
    if source is TitleSource.MARKUP:
        return DecodedLatex(text=collapse_whitespace(strip_markup(raw)), transforms=(MARKUP_STRIP,))
    return DecodedLatex(text=nfc(raw))


def strip_stamps(text: str) -> tuple[str, tuple[str, ...]]:
    """Step 2 of section 8.1: remove leading retraction stamps (``RETRACTED:``, ``Retracted
    article:``, ``WITHDRAWN:``, ``Notice of Retraction``). Returns the remaining text and the
    stamps, casefolded with whitespace collapsed. A stamp that would leave nothing is kept."""
    stamps: list[str] = []
    rest = text.lstrip()
    while True:
        match = STAMP_RE.match(rest)
        if match is None or not rest[match.end() :].strip():
            break
        stamps.append(" ".join(match.group(1).casefold().split()))
        rest = rest[match.end() :].lstrip()
    return rest, tuple(stamps)


def _strip_key_stamps(key: str) -> tuple[str, tuple[str, ...]]:
    stamps: list[str] = []
    while True:
        match = _KEY_STAMP_RE.match(key)
        if match is None:
            return key, tuple(stamps)
        stamps.append(match.group(1))
        key = key[match.end() :]


def _math_to_text(text: str) -> str:
    """Inline math as Unicode text (``$\\alpha$`` -> ``α``, ``$\\mathcal{O}(n)$`` -> ``𝒪(n)``,
    which NFKD folds to ``O(n)``): font and style macros keep only their argument. A lone
    Greek letter is then folded to its name (:func:`_greek_symbol`)."""
    if "$" not in text:
        return text

    def render(match: re.Match[str]) -> str:
        inner = match.group(2)
        out = decode_latex(match.group(0), profile=LatexProfile.RENDERED).text
        # Sub- and superscript marks are layout (``H$_2$O`` is printed H₂O, folded H2O).
        out = out.translate(_SCRIPT_MARKS)
        lead = " " if inner[:1].isspace() else ""
        trail = " " if inner[-1:].isspace() else ""
        return lead + out + trail

    return _MATH_RE.sub(render, text)


def _fold_once(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", _math_to_text(text).translate(_INVISIBLE))
    folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    # casefold can introduce combining marks (U+0130 -> i + U+0307): drop them as well
    folded = "".join(ch for ch in unicodedata.normalize("NFKD", folded) if not unicodedata.combining(ch))
    folded = _NON_WORD_RE.sub(" ", folded.translate(_HYPHEN_SLASH))
    return unicodedata.normalize("NFC", " ".join(_greek_symbol(t) for t in folded.split()))


def _greek_symbol(token: str) -> str:
    """A lone Greek letter is a symbol (``α-helix``, ``$\\alpha$-decay``): its name, so that
    both spellings give one key. Greek words are left alone."""
    if len(token) != 1 or not "\u03b1" <= token <= "\u03c9":
        return token
    name = unicodedata.name(token).rsplit(" ", 1)[-1].lower()
    return "lambda" if name == "lamda" else name


def fold_key(text: str) -> str:
    """Steps 3-6 of section 8.1 on decoded text: inline math to Unicode, invisible format
    characters (soft hyphen, zero-width space and joiners, BOM) deleted, NFKD, drop combining
    marks, casefold, hyphens and ``/`` to spaces, other punctuation to spaces, collapse
    whitespace, a lone Greek letter to its name (``α`` -> ``alpha``). The result is NFC
    (Hangul syllables are recomposed). Idempotent."""
    if text.isascii() and "$" not in text:
        return _fold_ascii(text)
    return fixpoint(_fold_once, scrub_surrogates(text))


def _fold_ascii(text: str) -> str:
    """:func:`fold_key` for ASCII text without inline math: every Unicode step of
    :func:`_fold_once` is the identity on ASCII (no invisible characters, no combining marks,
    ``casefold`` equals ``lower``, no lone Greek letter), and the result is already the fixed
    point, so one pass gives exactly the same key."""
    return " ".join(_NON_WORD_RE.sub(" ", text.lower().translate(_HYPHEN_SLASH)).split())


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = text[:limit]
    if text[limit] != " ":
        cut = head.rfind(" ")
        if cut > 0:
            head = head[:cut]
    return head.rstrip()


# -- public API ------------------------------------------------------------------------------


def normalize_title(
    raw: str,
    source: TitleSource = TitleSource.LATEX,
    *,
    lowercase_boolean_operators: bool = False,
    max_search_length: int = SEARCH_MAX_LENGTH,
) -> NormalizedTitle:
    """Decode once and derive the comparison key and the search form.

    ``lowercase_boolean_operators`` lower-cases the literal words ``AND``, ``OR`` and
    ``NOT`` in the search form (OpenAlex reads them as operators)."""
    decoded = decode_title(raw, source)
    rest, _ = strip_stamps(decoded.text)
    key, stamps = _strip_key_stamps(fold_key(decoded.text))
    search = clean(rest)
    if lowercase_boolean_operators:
        search = _BOOLEAN_OPS_RE.sub(lambda m: m.group(1).lower(), search)
    search = _truncate(search, max_search_length)
    return NormalizedTitle(
        decoded=decoded.text,
        key=key,
        search=search,
        stamps=stamps,
        unknown_macros=decoded.unknown_macros,
        reasons=decoded.reasons,
        key_transforms=(*decoded.transforms, TITLE_KEY),
        search_transforms=(*decoded.transforms, TITLE_SEARCH),
    )


def and_key(key: str) -> str:
    """``normalize.title_and@1``: a title key without the word ``and``. The key turns ``&`` into
    a space, so ``Rivers & reservoirs`` and ``Rivers and reservoirs`` have different keys; two
    titles whose keys differ only there are the same title written two ways. Used for equality
    only (the key itself, logical keys and similarity scores are unchanged)."""
    if "and" not in key.split():
        return key
    return " ".join(t for t in key.split() if t != "and")


def title_key(raw: str, source: TitleSource = TitleSource.LATEX) -> str:
    """The comparison key (``normalize.title_key@1``)."""
    return normalize_title(raw, source).key


def title_search_form(
    raw: str,
    source: TitleSource = TitleSource.LATEX,
    *,
    lowercase_boolean_operators: bool = False,
    max_length: int = SEARCH_MAX_LENGTH,
) -> str:
    """The search form (``normalize.title_search@1``)."""
    return normalize_title(
        raw,
        source,
        lowercase_boolean_operators=lowercase_boolean_operators,
        max_search_length=max_length,
    ).search


def main_title(text: str) -> str:
    """The main title of a decoded value: the text before its first ``:`` (whitespace
    collapsed). A value without a colon is its own main title."""
    return clean(text.split(":", 1)[0])


def notice_kind(key: str) -> str | None:
    """The notice word(s) a title key starts with (``erratum``, ``correction to``,
    ``retraction note``, ...), or ``None``. Apply to a :func:`title_key` result (stamps are
    already removed, so a retracted article is never mistaken for its notice)."""
    match = NOTICE_RE.match(key)
    return None if match is None else " ".join(match.group(1).split())


def protected_tokens(raw: str) -> TitleProtection:
    """Brace-protected groups of a raw ``.bib`` title value (without its field delimiters).

    A protected group is a top-level ``{...}`` group that is not a macro argument
    (``\\emph{x}``), not a BibTeX special character (``{\\"O}``) and not empty. If the whole
    value is one extra brace group, ``whole_braced`` is set and the groups inside it are
    reported. Never raises."""
    text = scrub_surrogates(raw)
    span = outer_group_span(text)
    whole = False
    start, end = 0, len(text)
    if span is not None:
        start, end = span
        whole = True
    tokens: list[ProtectedToken] = []
    for group in brace_groups(text, start, end):
        if group.is_argument or group.is_special or not group.inner.strip():
            continue
        decoded = latex_to_text(group.inner)
        tokens.append(
            ProtectedToken(
                start=group.start,
                end=group.end,
                raw=group.raw,
                text=decoded,
                key=fold_key(decoded),
            )
        )
    return TitleProtection(tokens=tuple(tokens), whole_braced=whole)
