# Unicode dashes are the subject matter here.
# ruff: noqa: RUF001, RUF002
"""Page ranges and article numbers: parse '123--130', en dashes, single pages, eLocators; validate
ascending ranges.

Implements VERIFICATION_PROTOCOL.md section 8.8 (``normalize.pages@1``):

1. ``pp.``/``p.`` prefixes and surrounding whitespace are removed;
2. ``–``, ``—``, ``−``, ``‐``, ``--`` (and ``-``) and the word ``to`` separate the first and
   last page;
3. an abbreviated last page is expanded (``1425-37`` -> ``1425``-``1437``) when it has fewer
   digits than the first page and is numerically smaller;
4. roman numerals (``xii–xv``) are kept as (lower-case) strings: they compare by string
   equality only, but their numeric value decides whether the range ascends;
5. a single token with a letter prefix (``e0123456``), or the value of ``eid``/
   ``articleno``, is an article number, not a page. Refinement: the prefix must be followed
   by at least three digits, so supplement and letter pages such as ``S12`` or ``L5`` stay
   pages;
6. provider values (Crossref ``page``/``article-number``, OpenAlex ``first_page``/
   ``last_page``, DBLP ``pages``) are parsed the same way (:func:`from_first_last`).

Pages written as ``article:page`` (ACM, ``1:1--1:12``) are ordered within one article.
A value listing several ranges (``1-5, 9-12``) keeps every segment; :attr:`Pages.first` and
:attr:`Pages.last` are the first and last page of the whole value. ``internal.page_range_
implausible`` (:func:`is_implausible`) and the predicate of ``bibtex.page_range_valid``
(:func:`page_range_valid`) are defined here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.normalize.text import clean, scrub_surrogates

__all__ = [
    "PAGES",
    "PAGE_RANGE_MAX",
    "TRANSFORM_IDS",
    "PageSegment",
    "Pages",
    "from_first_last",
    "is_implausible",
    "page_range_valid",
    "pages_equal",
    "parse_pages",
    "roman_value",
]

PAGES: Final = "normalize.pages@1"
TRANSFORM_IDS: Final[tuple[str, ...]] = (PAGES,)

#: VERIFICATION_PROTOCOL.md section 17: a journal or proceedings article longer than this
#: many pages is implausible (``internal.page_range_implausible``).
PAGE_RANGE_MAX: Final = 500

_UNPARSEABLE: Final = "pages_unparseable"
_PREFIX_RE: Final = re.compile(r"^(?:pp?\.?\s*|pages?\s+)", re.IGNORECASE)
_SEPARATOR_RE: Final = re.compile(r"\s*(?:--+|[-–—−‐‑‒]|\bto\b)\s*", re.IGNORECASE)
_LIST_SPLIT_RE: Final = re.compile(r"\s*[,;]\s*|\s+and\s+", re.IGNORECASE)
_NUMBER_RE: Final = re.compile(r"[0-9]+")
# A range whose endpoints carry thousands separators (``1,234--1,240``): both endpoints are
# grouped numbers, or one is and the other has at least four digits. A lone ``1,234`` stays a
# list (pages 1 and 234), which it may well be.
_GROUPED: Final = r"[0-9]{1,3}(?:,[0-9]{3})+"
_GROUPED_RANGE_RE: Final = re.compile(
    rf"(?<![0-9,])({_GROUPED}|[0-9]{{4,}})(\s*(?:--+|[-–—−‐‑‒])\s*)({_GROUPED}|[0-9]{{4,}})(?![0-9,])"
)
_PREFIXED_RE: Final = re.compile(r"([A-Za-z]{1,3})([0-9]+)")
_SUFFIXED_RE: Final = re.compile(r"([0-9]+)([A-Za-z]{1,2})")
_COLON_RE: Final = re.compile(r"([0-9]+):([0-9]+)")
_ROMAN_RE: Final = re.compile(
    r"(?=[ivxlcdm])m{0,4}(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})", re.IGNORECASE
)
_OPEN_END_RE: Final = re.compile(r"\s*(?:\+|ff\.?|f\.?)$", re.IGNORECASE)
_ROMAN_VALUES: Final = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}

TokenKind = Literal["arabic", "roman", "prefixed", "suffixed", "colon", "other"]


def roman_value(token: str) -> int | None:
    """The value of a well-formed roman numeral (``xii`` -> 12), else ``None``."""
    if not token or not _ROMAN_RE.fullmatch(token):
        return None
    total = 0
    lowered = token.lower()
    for i, ch in enumerate(lowered):
        value = _ROMAN_VALUES[ch]
        nxt = _ROMAN_VALUES[lowered[i + 1]] if i + 1 < len(lowered) else 0
        total += -value if value < nxt else value
    return total


def _kind(token: str) -> TokenKind:
    if _NUMBER_RE.fullmatch(token):
        return "arabic"
    if roman_value(token) is not None:
        return "roman"
    if _PREFIXED_RE.fullmatch(token):
        return "prefixed"
    if _SUFFIXED_RE.fullmatch(token):
        return "suffixed"
    if _COLON_RE.fullmatch(token):
        return "colon"
    return "other"


def _canonical_token(token: str) -> str:
    kind = _kind(token)
    if kind == "arabic":
        return token.lstrip("0") or "0"
    if kind == "roman":
        return token.lower()
    return token


@dataclass(frozen=True, slots=True)
class PageSegment:
    """One page or one range. ``last`` is ``None`` for a single page. ``expanded`` records an
    abbreviated last page that was expanded; ``ascending`` is ``None`` when the order of the
    two pages cannot be decided (different token kinds)."""

    first: str
    last: str | None = None
    expanded: bool = False
    ascending: bool | None = None
    open_ended: bool = False

    @property
    def count(self) -> int | None:
        """Number of pages for an arabic or roman range (``None`` otherwise)."""
        if self.last is None:
            return 1
        a, b = _ordinal(self.first), _ordinal(self.last)
        if a is None or b is None or a[0] != b[0] or b[1] < a[1]:
            return None
        return b[1] - a[1] + 1


def _ordinal(token: str) -> tuple[str, int] | None:
    """(class, number) used to order two pages: same prefix or suffix, or both roman."""
    kind = _kind(token)
    if kind == "arabic":
        return ("", int(token))
    if kind == "roman":
        value = roman_value(token)
        return None if value is None else ("roman", value)
    if kind == "prefixed":
        match = _PREFIXED_RE.fullmatch(token)
        assert match is not None
        return ("p:" + match.group(1).lower(), int(match.group(2)))
    if kind == "suffixed":
        match = _SUFFIXED_RE.fullmatch(token)
        assert match is not None
        return ("s:" + match.group(2).lower(), int(match.group(1)))
    if kind == "colon":
        match = _COLON_RE.fullmatch(token)
        assert match is not None
        return ("c:" + match.group(1), int(match.group(2)))
    return None


@dataclass(frozen=True, slots=True)
class Pages:
    """The parsed value of a ``pages`` field (or a provider's pages).

    ``kind``: ``range`` (at least one segment with two pages), ``single`` (one page),
    ``article_number`` (``e0123456`` or an ``eid``/``articleno`` value, kept in
    ``article_number``), or ``None`` when nothing could be parsed (reason
    ``pages_unparseable``)."""

    raw: str
    segments: tuple[PageSegment, ...] = ()
    article_number: str | None = None
    kind: Literal["range", "single", "article_number"] | None = None
    reasons: tuple[str, ...] = ()
    transforms: tuple[str, ...] = (PAGES,)

    @property
    def first(self) -> str | None:
        return self.segments[0].first if self.segments else None

    @property
    def last(self) -> str | None:
        if not self.segments:
            return None
        tail = self.segments[-1]
        return tail.last if tail.last is not None else tail.first

    @property
    def ascending(self) -> bool | None:
        """``False`` when some range descends; ``True`` when every range ascends; ``None``
        when some order cannot be decided or there is no range."""
        flags = [s.ascending for s in self.segments if s.last is not None]
        if not flags:
            return None
        if any(f is False for f in flags):
            return False
        return None if any(f is None for f in flags) else True

    @property
    def page_count(self) -> int | None:
        counts = [s.count for s in self.segments]
        if not counts or any(c is None for c in counts):
            return None
        return sum(c for c in counts if c is not None)

    def bibtex(self) -> str | None:
        """Canonical BibTeX form: ``first--last`` with ``--``, segments joined by ``,``."""
        if self.kind == "article_number":
            return self.article_number
        if not self.segments:
            return None
        parts = [s.first if s.last is None else f"{s.first}--{s.last}" for s in self.segments]
        return ",".join(parts)


def _expand(first: str, last: str) -> tuple[str, bool]:
    """Step 3: ``1425``-``37`` -> ``1437`` when ``last`` is shorter and numerically smaller."""
    if (
        _NUMBER_RE.fullmatch(first)
        and _NUMBER_RE.fullmatch(last)
        and len(last) < len(first)
        and int(last) < int(first)
    ):
        return first[: len(first) - len(last)] + last, True
    pre_a, pre_b = _PREFIXED_RE.fullmatch(first), _PREFIXED_RE.fullmatch(last)
    if pre_a and pre_b and pre_a.group(1).lower() == pre_b.group(1).lower():
        digits, expanded = _expand(pre_a.group(2), pre_b.group(2))
        if expanded:
            return pre_b.group(1) + digits, True
    if pre_a and _NUMBER_RE.fullmatch(last):
        # "S12-19": the prefix carries over
        digits, expanded = _expand(pre_a.group(2), last)
        return pre_a.group(1) + digits, True
    return last, False


def _segment(text: str) -> PageSegment | None:
    text = text.strip().strip(".").strip()
    open_ended = False
    if _OPEN_END_RE.search(text) and not roman_value(text):
        stripped = _OPEN_END_RE.sub("", text)
        if stripped and _kind(stripped) != "other":
            text, open_ended = stripped, True
    parts = [p for p in _SEPARATOR_RE.split(text) if p != ""]
    if len(parts) == 1 and _SEPARATOR_RE.fullmatch(text) is None:
        token = parts[0]
        if " " in token or _kind(token) == "other":
            return None
        return PageSegment(first=_canonical_token(token), open_ended=open_ended)
    if len(parts) != 2 or any(" " in p for p in parts):
        return None
    first, last = parts
    if _kind(first) == "other" or _kind(last) == "other":
        return None
    last, expanded = _expand(first, last)
    first_c, last_c = _canonical_token(first), _canonical_token(last)
    a, b = _ordinal(first_c), _ordinal(last_c)
    ascending = None if a is None or b is None or a[0] != b[0] else a[1] <= b[1]
    return PageSegment(first=first_c, last=last_c, expanded=expanded, ascending=ascending)


def _is_article_number(token: str) -> bool:
    match = _PREFIXED_RE.fullmatch(token)
    return match is not None and roman_value(token) is None and len(match.group(2)) >= 3


def _ungroup(match: re.Match[str]) -> str:
    first, sep, last = match.group(1), match.group(2), match.group(3)
    if "," not in first and "," not in last:
        return match.group(0)
    return first.replace(",", "") + sep + last.replace(",", "")


def parse_pages(raw: str | None, *, article_number: str | None = None) -> Pages:
    """Parse a ``pages`` value. ``article_number`` is the entry's ``eid``/``articleno`` (or a
    provider's ``article-number``); it is used when ``raw`` is empty, and recorded otherwise."""
    text = clean(scrub_surrogates(raw or "")).strip("{}").strip()
    art = clean(scrub_surrogates(article_number or "")) or None
    if not text:
        if art is not None:
            return Pages(raw or "", article_number=art, kind="article_number")
        return Pages(raw or "")
    text = _PREFIX_RE.sub("", text).strip()
    text = _GROUPED_RANGE_RE.sub(_ungroup, text)
    if _is_article_number(text) and _SEPARATOR_RE.search(text) is None:
        return Pages(raw or "", article_number=text, kind="article_number")
    segments: list[PageSegment] = []
    for chunk in _LIST_SPLIT_RE.split(text):
        if not chunk.strip():
            continue
        segment = _segment(_PREFIX_RE.sub("", chunk.strip()))
        if segment is None:
            return Pages(raw or "", article_number=art, reasons=(_UNPARSEABLE,))
        segments.append(segment)
    if not segments:
        return Pages(raw or "", article_number=art, reasons=(_UNPARSEABLE,))
    kind: Literal["range", "single"] = "range" if any(s.last is not None for s in segments) else "single"
    return Pages(raw or "", tuple(segments), art, kind)


def from_first_last(first: str | None, last: str | None, *, article_number: str | None = None) -> Pages:
    """Pages from separate first/last values (OpenAlex ``biblio``), parsed like a field."""
    a = clean(first or "")
    b = clean(last or "")
    if a and b and a != b:
        return parse_pages(f"{a}--{b}", article_number=article_number)
    return parse_pages(a or b, article_number=article_number)


def page_range_valid(raw: str | None, *, article_number: str | None = None) -> bool:
    """Predicate of ``bibtex.page_range_valid`` (CP-SYN-009): the value is a page, an article
    number or a list of ascending ranges. An empty value is valid (nothing to check)."""
    if not (raw or "").strip():
        return True
    pages = parse_pages(raw, article_number=article_number)
    if pages.kind is None:
        return False
    return pages.ascending is not False


def is_implausible(pages: Pages, *, max_pages: int = PAGE_RANGE_MAX) -> bool:
    """``internal.page_range_implausible``: a descending range (after expansion) or a range
    longer than ``max_pages``. The caller restricts this to journal/proceedings articles."""
    if pages.ascending is False:
        return True
    count = pages.page_count
    return count is not None and count > max_pages


def _number_key(value: str) -> str:
    """An article number for comparison: case folded; leading zeros of a numeric value are not
    significant (a page value "061102" is read as page 61102, the article number is "061102")."""
    v = value.casefold()
    return v.lstrip("0") or "0" if v.isdigit() else v


def pages_equal(a: Pages, b: Pages) -> bool | None:
    """Compare two parsed values: first and last page by string equality (roman numerals
    included), or article numbers. ``None`` when either side has nothing to compare."""
    if a.kind == "article_number" or b.kind == "article_number":
        left = a.article_number or a.first
        right = b.article_number or b.first
        if left is None or right is None:
            return None
        return _number_key(left) == _number_key(right)
    if a.first is None or b.first is None:
        return None
    return a.first == b.first and a.last == b.last
