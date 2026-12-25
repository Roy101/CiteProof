"""Read tier of one reference of a plain-text list (:class:`~citeproof.model.enums.ReadTier`).

The gate decides how far a reference may be trusted. It is deliberately conservative: anything
doubtful makes the reference ``unreadable`` (reported, never looked up, never accused) unless a
clean DOI lets it be checked by that identifier alone.

First the confidence caps of :mod:`.caps` are applied (they only lower confidences). Then the
tier is ``unreadable`` when any of these holds (reason codes in parentheses):

* the list could not be split reliably (``segmentation_failed``);
* the text held control characters or undecodable characters (``invisible_control_characters``,
  ``text_encoding_damaged``, :mod:`.normalize`);
* the text looks like two or more references run together (``entry_merged_suspected``,
  :func:`merged_suspected`);
* the text fails the entry shape test (``entry_too_short``, ``entry_too_long``,
  ``no_year_no_identifier``).

Otherwise ``readable`` when the boundary is certain (HIGH), the reference style was detected
(``style_detection_weak`` otherwise), the parse is stable in the second-best style
(``parse_unstable`` otherwise: never accused; in an author-year list the title is also lowered
to LOW, so the reference is not read, unless the second-best style only reads the same title
further on: ``unstable_title``), the grammar read the entry at HIGH with no generic fallback,
and the title, the first author and the year are each read at HIGH after the caps. For a Word
or OpenDocument list the title running into or out of italic text across a sentence end
(``title_overlaps_emphasis``: :func:`emphasis_overlap`) lowers the title to LOW. A reference
that is not readable is ``identifier_only`` when its DOI was read at HIGH (a single reading),
else ``unreadable`` (``unparseable``). A DOI with a word glued to its end
(``identifier_glued_to_text``, the shorter reading kept as an alternative) or followed by an
ellipsis (``identifier_cut_short``) is lowered to LOW and its reason added to the entry, so it
is never clean and the reference is never accused.

``identity_fields_high`` (VERIFICATION_PROTOCOL.md section 7.3) holds for a readable reference
whose entry, title, author and year carry no reason code of
:data:`~citeproof.core.refparse.reasons.IDENTITY_UNRELIABLE_REASONS`; only such a reference may
ever receive an accusing verdict. It is the same test as
:func:`citeproof.core.verdict.policy.identity_fields_high` applied to the record.

The gate never changes a value. For an ``unreadable`` reference it lowers every field and the
entry to LOW (so nothing downstream can mistake a value for a reliable one) and adds the
reasons. Pure and deterministic.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Final

from citeproof.core.refparse.authors import ParsedField, ParsedReference, make_uncertainty
from citeproof.core.refparse.numeric import DOI_SLASH, SICI_PART
from citeproof.core.refparse.reasons import DOI_ONLY_REASON, IDENTITY_UNRELIABLE_REASONS
from citeproof.formats.reflist.caps import cap_reference
from citeproof.formats.reflist.split import (
    MAX_ENTRY_CHARS,
    complete_reference,
    is_inner_label,
    opens_like_reference,
    shape_problem,
)
from citeproof.model.enums import Confidence, ReadTier
from citeproof.model.fields import Alternative

__all__ = [
    "DOI_ONLY_REASON",
    "GateResult",
    "doi_only",
    "emphasis_overlap",
    "gate",
    "identity_high",
    "merged_suspected",
    "second_reference_opening",
]

_DOI_RE: Final = re.compile(rf"10\.[0-9]{{4,9}}{DOI_SLASH}[^\s\"<>]+{SICI_PART}?")
_DOI_VALUE_RE: Final = re.compile(r"^10\.[0-9]{4,9}/\S+$")
_PAREN_YEAR_RE: Final = re.compile(r"\((?:1[5-9][0-9][0-9]|20[0-9][0-9])[a-z]?\)")
#: An author-year opening after the end of a sentence or after an identifier or URL:
#: ``. Family, X. (2019)`` or ``https://doi.org/10.1/x Family, X. (2019)``. Every quantifier is
#: bounded, so a long run without spaces is scanned in linear time.
_SECOND_OPENING_RE: Final = re.compile(
    r"(?:[.)]|(?:https?://|doi:|10\.[0-9]{4,9}/)\S{0,300})\s+"
    r"[A-Z][^\s,.;:()]{1,40}(?:[ \-][A-Z][^\s,.;:()]{1,40})?,\s(?:[A-Z]\.\s?(?:-?[A-Z]\.\s?)?){1,3}"
    r"[^.()]{0,160}?\(\s*(?:1[5-9][0-9][0-9]|20[0-9][0-9])[a-z]?\s*\)"
)
#: A token that ends a sentence (``Press.``, ``(2019).``, ``67.``, a closing quote), ends with a
#: page number (``8:201-219``: Springer prints no final full stop) or is an identifier or URL:
#: the next token may open another reference.
_SENTENCE_END_TOKEN_RE: Final = re.compile(
    r"(?:[.)\]\"\u201d\u2019?!0-9]$|^(?:https?://|doi:|10\.[0-9]{4,9}/))"
)
_TOKEN_RE: Final = re.compile(r"\S+")
#: One family name followed by the year in brackets and the title (Harvard: ``Marshall (1999) A
#: Critical Commentary``). Only for a second reference inside a reference, where both parts must
#: hold a whole reference; a venue word (``Nature (2019) 12``) is not a name.
_NAME_PAREN_YEAR_RE: Final = re.compile(
    r"^(?P<w>[A-Z\u00c0-\u00de][a-z\u00df-\u024f'\u2019\-]{2,40})\s\(\s*(?:1[5-9][0-9][0-9]|20[0-9][0-9])[a-z]?\s*\)"
    r"[.,]?\s+[A-Z\u00c0-\u00de\"\u201c\u2018]"
)
_NOT_NAMES: Final = frozenset(
    {"nature", "science", "cell", "lancet", "proceedings", "journal", "review", "bulletin", "annals"}
    | {"transactions", "letters", "press", "university", "report", "vol", "volume", "issue", "part"}
    | {"chapter", "edition", "series"}
)
_OPENING_MIN_OFFSET: Final = 40
#: A complete journal locator: a volume with its issue in brackets and a page or page range
#: (``12 (3): 145-167``, ``12(3), 145-167``, ``2019;12(3):145-67``, ``9(2), pp. 40-52``), or
#: ``vol. 12, no. 3`` with pages after it. ``gate.second_locator@1``: two of them after the
#: title are two references run together.
_LOCATOR_BLOCK_RE: Final = re.compile(
    r"(?<![0-9A-Za-z])[0-9]{1,4}\s?\(\s?[0-9A-Za-z][0-9A-Za-z/\u2013\u2014 -]{0,10}\)\s?[:,]\s?"
    r"(?:pp?\.\s?)?[A-Za-z]?[0-9]{1,6}(?:\s?[\u2013\u2014-]{1,2}\s?[A-Za-z]?[0-9]{1,6})?(?![0-9])"
    r"|\bvol\.\s?[0-9]{1,4},\s?no\.\s?[0-9A-Za-z]{1,6},[^.;]{0,40}?\bpp?\.\s?[0-9]{1,6}",
    re.IGNORECASE,
)
#: Reasons of the reader that make the text itself unreliable (:mod:`.normalize`).
_DAMAGE_REASONS: Final = frozenset({"invisible_control_characters", "text_encoding_damaged"})
_LONG_FACTOR: Final = 3
_LONG_MIN_CHARS: Final = 600
_IDENTITY_FIELDS: Final = ("title", "year")
_NAME_FIELDS: Final = ("author", "editor")


@dataclass(frozen=True, slots=True)
class GateResult:
    """The tier, the reasons, the reference with the caps (and for ``unreadable`` the LOW
    floor) applied, and whether its identity fields may support an accusation."""

    tier: ReadTier
    reasons: tuple[str, ...]
    parsed: ParsedReference
    identity_fields_high: bool = False


def _dois(text: str) -> set[str]:
    return {m.group(0).rstrip(".,;)").casefold() for m in _DOI_RE.finditer(text)}


def second_reference_opening(text: str, after: int = 0) -> int | None:
    """The offset of a second reference inside ``text``, or None.

    A second reference starts at a token that follows a sentence end, a number or an identifier
    or URL
    (optionally after a reference number such as ``[2]``, ``2.1`` or ``a)``), opens like a
    reference in any style (:func:`~citeproof.formats.reflist.split.opens_like_reference`:
    ``Family, X.``, ``Family, Given``, ``Family XY,``, ``X. Family,``, ``Given Family. 2019.``,
    an organisation followed by a year in brackets, ``Family (2019) Title``), when both the text
    before it and the text
    from it on hold a whole reference (the entry shape and a year outside identifiers). A
    reference that names another reference inside its title is the rare false alarm; it is
    then not read (never accused). Only openings at or after ``after`` count (the end of the
    title the grammar read: a title that starts with a name is not a second reference). Text
    longer than the entry limit is not scanned (it is never readable)."""
    if len(text) > MAX_ENTRY_CHARS:
        return None
    tokens = list(_TOKEN_RE.finditer(text))
    for k in range(1, len(tokens)):
        prev, tok = tokens[k - 1], tokens[k]
        if (
            tok.start() < max(_OPENING_MIN_OFFSET, after)
            or _SENTENCE_END_TOKEN_RE.search(prev.group(0)) is None
        ):
            continue
        start = tok.start()
        if is_inner_label(tok.group(0)) and k + 1 < len(tokens):
            start = tokens[k + 1].start()
        rest = text[start:]
        if not (opens_like_reference(rest) or _name_and_year(rest)):
            continue
        if complete_reference(text[: tok.start()]) and complete_reference(rest):
            return tok.start()
    return _glued_opening(text, after)


#: A place inside a token where a sentence end, a closing bracket or quote, or a page number is
#: followed at once by a capital letter (``145\u2013167.Brennan``, ``145\u2013167Brennan``): two
#: references glued together when a copy dropped the line break between them.
_GLUED_RE: Final = re.compile(
    r"(?<=[.)\]\"\u201d\u2019?!0-9])(?=[A-Z\u00c0-\u00de][a-z\u00df-\u024f'\u2019\-]{1,40}[,\s])"
)


def _glued_opening(text: str, after: int) -> int | None:
    """The offset of a second reference glued to the end of the first with no space between
    them (:data:`_GLUED_RE`), when the text before it and the text from it on each hold a whole
    reference and the second opens like a reference by its authors. Places inside an identifier
    or a web address are not considered."""
    for m in _GLUED_RE.finditer(text):
        at = m.start()
        if at < max(_OPENING_MIN_OFFSET, after):
            continue
        token_start = text.rfind(" ", 0, at) + 1
        if _IDENTIFIER_START_RE.match(text, token_start) is not None:
            continue
        rest = text[at:]
        if not (opens_like_reference(rest) or _name_and_year(rest)):
            continue
        if complete_reference(text[:at]) and complete_reference(rest):
            return at
    return None


_IDENTIFIER_START_RE: Final = re.compile(r"(?:https?://|doi:|www\.|10\.[0-9]{4,9}/)", re.IGNORECASE)


def _name_and_year(text: str) -> bool:
    """``text`` opens with one family name, the year in brackets and a title (``Marshall (1999)
    A Critical Commentary``), not with a venue word."""
    m = _NAME_PAREN_YEAR_RE.match(text)
    return m is not None and m.group("w").casefold() not in _NOT_NAMES


#: A year slot of a reference head: ``(2014)``, ``(n.d.)``, ``, 2017.`` or ``. 2013.``.
_HEAD_YEAR_RE: Final = re.compile(
    r"\(\s*(?:(?:1[5-9][0-9]{2}|20[0-9]{2})[a-z]?|n\.\s?d\.)\s*\)|[.,]\s(?:1[5-9][0-9]{2}|20[0-9]{2})[a-z]?\.(?=\s|$)"
)
#: The end of a whole reference at the end of a line: a page range, a DOI or a URL, then a stop.
_STRONG_END_RE: Final = re.compile(
    r"(?:[0-9]\s*[\u2013\u2014-]\s*[0-9]+\.|^\S*10\.[0-9]{4,9}/\S+|^https?://\S+|\bIEEE\.|\bPress\.)$"
)
_HEAD_SPAN: Final = 120
#: A DOI or URL, then on the same line a capitalised name and the year slot of a head within
#: 80 characters: the next reference glued after a whole one (line breaks lost).
_LINK_TOKEN_RE: Final = re.compile(r"(?<!\S)\S*(?:10\.[0-9]{4,9}/|https?://)\S*[ \t]+")
_HEAD_AFTER_LINK_RE: Final = re.compile(
    r"[A-Z\u00c0-\u00de][^\s,]{1,40}[^\n]{0,80}?"
    r"(?:\(\s*(?:1[5-9][0-9]{2}|20[0-9]{2})[a-z]?\s*\)|[.,]\s(?:1[5-9][0-9]{2}|20[0-9]{2})[a-z]?\.(?=\s|$))"
)
_LAST_TOKEN_CHARS: Final = 300


def _ends_whole(line: str) -> bool:
    """The line ends with a page range and a stop, a DOI, a URL, ``IEEE.`` or ``Press.`` (only
    its last token is looked at, so a long line costs no more than its length)."""
    tail = line[-_LAST_TOKEN_CHARS:].rsplit(None, 1)
    last = tail[-1] if tail else ""
    return _STRONG_END_RE.search(last) is not None or _STRONG_END_RE.search(line[-40:]) is not None


def _link_then_head(text: str) -> bool:
    """A DOI or URL token, then on its line a capitalised name and a head's year slot within 80
    characters (:data:`_HEAD_AFTER_LINK_RE`); each token is looked at once."""
    for m in _LINK_TOKEN_RE.finditer(text):
        if _HEAD_AFTER_LINK_RE.match(text, m.end(), m.end() + 200) is not None:
            return True
    return False


def line_start_head(text: str) -> tuple[bool, bool]:
    """``split.line_head@1``: (sign, strong) for a line after the first one that holds the year
    slot of a reference head within its first 120 characters, after some text of its own (the
    names), while the line before it ends a sentence: the line looks like the start of the next
    reference (an authorless or corporate head the splitter did not take as a new entry).
    ``strong`` when the line before ends with a page range, a DOI or a URL and a stop: then a
    whole reference ends there; also strong for a DOI or URL followed on its own line by a
    capitalised name and a head's year slot (:func:`_link_then_head`; line breaks lost)."""
    lines = text.split("\n")
    sign = strong = False
    for prev, line in pairwise(lines):
        p = prev.rstrip()
        if (not p or p[-1] not in ".)") and not _ends_whole(p):
            continue
        m = _HEAD_YEAR_RE.search(line[:_HEAD_SPAN])
        if m is None or (len(line[: m.start()].strip()) < 2 and not line.lstrip().startswith("(")):
            continue
        sign = True
        if _ends_whole(p):
            strong = True
    if _link_then_head(text):
        sign = strong = True
    return sign, strong


def merged_suspected(
    text: str, median_length: float, *, author_date: bool, title_end: int = 0, lines: Sequence[str] = ()
) -> bool:
    """Does ``text`` look like several references run together?

    Two distinct DOIs decide it alone, and so do two complete journal locators after the title
    (:data:`_LOCATOR_BLOCK_RE`: ``12 (3): 145-167`` and ``3 (1): 7-15``), and so does a second
    reference opening after a whole
    reference after the title (:func:`second_reference_opening`, any style; ``title_end`` is the
    end of the title in ``text``), and a line that opens like a reference head after a line
    that ends a whole reference (:func:`line_start_head`, strong); otherwise two of: such a
    line after any sentence end, an author-year
    opening after a sentence end past the first 40 characters, two parenthesized years in an
    author-date list, a DOI printed twice, and a length above three times the list's median and
    600 characters. ``lines`` are the reference's own lines before they were joined into
    ``text`` (the line test needs the line breaks; ``text`` alone serves for one line)."""
    if len(_dois(text)) >= 2:
        return True
    if second_reference_opening(text, title_end) is not None:
        return True
    if len(_LOCATOR_BLOCK_RE.findall(text, title_end)) >= 2:
        # two complete volume(issue): pages blocks after the title (``gate.second_locator@1``)
        return True
    signs = 0
    head, strong = line_start_head(text)
    if len(lines) > 1:
        head2, strong2 = line_start_head("\n".join(lines))
        head, strong = head or head2, strong or strong2
    if strong:
        return True
    if head:
        signs += 1
    if len(_DOI_RE.findall(text)) >= 2:
        signs += 1
    if any(
        m.start() >= _OPENING_MIN_OFFSET for m in _SECOND_OPENING_RE.finditer(text[: 2 * MAX_ENTRY_CHARS])
    ):
        signs += 1
    if author_date and len(_PAREN_YEAR_RE.findall(text)) >= 2:
        signs += 1
    if len(text) > _LONG_MIN_CHARS and len(text) > _LONG_FACTOR * median_length:
        signs += 1
    return signs >= 2


def _high(f: ParsedField | None) -> bool:
    return (
        f is not None
        and f.value is not None
        and bool(f.value.strip())
        and f.uncertainty.confidence.rank >= Confidence.HIGH.rank
    )


def _identity_high(p: ParsedReference) -> bool:
    if any(not _high(p.field(name)) for name in _IDENTITY_FIELDS):
        return False
    authors = p.authors
    if authors is None or not authors.persons:
        return False
    return any(_high(p.field(name)) for name in _NAME_FIELDS)


def identity_high(p: ParsedReference, tier: ReadTier) -> bool:
    """A readable reference whose entry and identity fields are HIGH and carry no reason of
    :data:`IDENTITY_UNRELIABLE_REASONS` (module docstring)."""
    if tier is not ReadTier.READABLE or p.uncertainty.confidence.rank < Confidence.HIGH.rank:
        return False
    if IDENTITY_UNRELIABLE_REASONS & set(p.uncertainty.reasons):
        return False
    for name in ("title", "year", "author"):  # an editor alone is not enough, as in the policy
        f = p.field(name)
        if not _high(f) or f is None or IDENTITY_UNRELIABLE_REASONS & set(f.uncertainty.reasons):
            return False
    return True


_SENTENCE_END: Final = (".", "?", "!")


def _found(piece: str, text: str) -> Iterable[tuple[int, int]]:
    words = piece.split()
    if not words:
        return ()
    pattern = re.compile(r"\s+".join(map(re.escape, words)))
    return [(m.start(), m.end()) for m in pattern.finditer(text)]


def emphasis_overlap(p: ParsedReference, text: str, italic: Iterable[str]) -> bool:
    """Does the title run into, or out of, text set in italics?

    ``italic`` are the italic pieces of the reference as printed in the document and ``text``
    the reference text the grammar read. True when an italic piece starts inside the title
    right after a sentence end (``Deep learning. *Nature*``: the journal name was read as part
    of the title), or when the title starts with an italic piece and continues past its end
    after a sentence end (``*Thinking, fast and slow*. Farrar``: the publisher was read as
    part of the title). An italic word inside a title (a species name) is not a sign. Only
    ever lowers confidence."""
    f = p.field("title")
    if f is None or f.span is None or not f.value:
        return False
    ts, te = f.span
    while te > ts and not text[te - 1].isalnum():
        te -= 1
    for piece in italic:
        for a, b in _found(piece, text):
            if ts < a < te and text[ts:a].rstrip().endswith(_SENTENCE_END):
                return True
            if a <= ts < b < te:
                rest = text[b:te].lstrip()
                if rest.startswith(_SENTENCE_END) and any(ch.isalnum() for ch in rest):
                    return True
    return False


def _title_lowered(p: ParsedReference, reason: str) -> ParsedReference:
    """``p`` with the title at most LOW and ``reason`` added to it (values unchanged)."""
    fields = []
    for f in p.fields:
        if f.name == "title":
            u = f.uncertainty
            conf = u.confidence if u.confidence.rank <= Confidence.LOW.rank else Confidence.LOW
            f = replace(f, uncertainty=make_uncertainty(conf, sorted({*u.reasons, reason}), u.alternatives))
        fields.append(f)
    return replace(p, fields=tuple(fields))


def _clean_doi(p: ParsedReference) -> bool:
    f = p.field("doi")
    return (
        _high(f)
        and f is not None
        and f.value is not None
        and _DOI_VALUE_RE.match(f.value.strip()) is not None
        and not f.uncertainty.alternatives
    )


#: A word glued to the end of a DOI (``10.1/x.2019PMID:3123``, ``...0145Retrieved``).
_GLUED_WORD_RE: Final = re.compile(
    r"(?<=[0-9a-z.)])(?:PMID|PMCID|ISBN|ISSN|Retrieved|Available|Accessed|URL)", re.IGNORECASE
)
_ELLIPSIS: Final = ("...", "\u2026")
#: A note before an identifier that names another work than the reference (``Dataset:``,
#: ``Data available at``, ``Supplementary material``, ``Reprinted from``, ``Erratum in``,
#: ``Comment in``, ``Retraction in``, ``Originally published``) after the title:
#: ``gate.identifier_annotated@2``.
_ANNOTATION_CUE_RE: Final = re.compile(
    r"\b(?:data\s?set|data\s+(?:availab\w*|deposited|archived|(?:are|is)\s+available|at|from)"
    r"|data\s*:|supplement(?:ary|al)\s+(?:material|data|information|file)s?"
    r"|reprint(?:ed)?\s+(?:from|in)|(?:originally|first)\s+published|republished\s+(?:in|from)"
    r"|errat(?:um|a)|corrigend(?:um|a)|correction\s+(?:in|to)|comment(?:ary)?\s+(?:in|on)\s*:"
    r"|retraction(?:\s+(?:in|of|notice))?\s*:|retracted\s+(?:in|by)|update[ds]?\s+in\s*:"
    r"|(?:code|software)\s+(?:availab\w*|at|from))(?!\w)",
    re.IGNORECASE,
)
_ANNOTATION_WINDOW: Final = 120
#: A space or tab after a DOI followed by a token that may continue its suffix (digits, ``.``,
#: ``-`` or ``_`` first), up to the end of the reference or a delimiter: a word processor or a
#: PDF viewer may join the lines of a broken DOI with a space (``10.9999/jfd.2019.01 45``).
_SPACED_TAIL_RE: Final = re.compile(r"[ \t\u00a0]+([0-9._\-][0-9A-Za-z._\-]*?)[.,;]?(?=$|[\s)\]])")


def _doi_damage(p: ParsedReference, text: str) -> tuple[str, Alternative | None] | None:
    """Why the DOI as read is not the printed DOI, with another reading when there is one: a
    note before it that names another work (``identifier_annotated``), a
    word glued to its end (``identifier_glued_to_text``), an ellipsis at or right after its end
    (``identifier_cut_short``), or a space or tab read as its end with a token after it that may
    continue the suffix (a line break joined with a space: ``identifier_cut_short``, with the
    joined reading as another reading, which is looked up too)."""
    f = p.field("doi")
    if f is None or not f.value:
        return None
    value = f.value.strip()
    if f.span is not None:
        start = max(0, f.span[0] - _ANNOTATION_WINDOW)
        title = p.field("title")
        if title is not None and title.span is not None and title.span[1] <= f.span[0]:
            # a cue inside the title is the work's own name (``Data from: ...``, ``Correction
            # to: ...``), and its identifier is its own (``gate.identifier_annotated@2``)
            start = max(start, title.span[1])
        if _ANNOTATION_CUE_RE.search(text, start, f.span[0]):
            # a note before the identifier says it names a dataset, a reprint, an erratum or a
            # comment: it is not certainly the reference's own (``gate.identifier_annotated@2``)
            return "identifier_annotated", None
    glued = _GLUED_WORD_RE.search(value)
    if glued is not None and glued.start() > value.find("/") > 0:
        return "identifier_glued_to_text", Alternative(reading=value[: glued.start()].rstrip("."))
    after = text[f.span[1] : f.span[1] + 3] if f.span is not None else ""
    if value.endswith(_ELLIPSIS) or after.lstrip().startswith(_ELLIPSIS):
        return "identifier_cut_short", None
    if after.startswith(("<", ">")):
        # a DOI read up to an angle bracket it holds (a SICI-style DOI of another shape)
        return "identifier_cut_short", None
    if (
        re.search(r">[0-9]\.[0-9]\.[A-Z]{2};[0-9]$", value)
        and after[:1]
        and not (after[:1].isspace() or after[:1] in ".,;)]")
    ):
        # a SICI-style DOI read up to its ";N" with more printed right after it (a check
        # character the reading did not take): where it ends is not certain
        return "identifier_cut_short", None
    if f.span is not None and text[f.span[1] - 1 : f.span[1]].isalnum():
        tail = _SPACED_TAIL_RE.match(text, f.span[1])
        if tail is not None and any(ch.isalnum() for ch in tail.group(1)):
            return "identifier_cut_short", Alternative(reading=value + tail.group(1))
    return None


def _doi_lowered(p: ParsedReference, reason: str, alternative: Alternative | None) -> ParsedReference:
    """``p`` with the DOI at most LOW (with ``alternative`` as another reading) and ``reason`` on
    the DOI and the entry (values unchanged): it supports no correction and no accusation."""
    fields = []
    for f in p.fields:
        if f.name == "doi":
            u = f.uncertainty
            conf = u.confidence if u.confidence.rank <= Confidence.LOW.rank else Confidence.LOW
            alts = (*u.alternatives, alternative) if alternative is not None else u.alternatives
            f = replace(f, uncertainty=make_uncertainty(conf, sorted({*u.reasons, reason}), alts))
        fields.append(f)
    u = p.uncertainty
    return replace(
        p,
        fields=tuple(fields),
        uncertainty=make_uncertainty(u.confidence, sorted({*u.reasons, reason}), u.alternatives),
    )


def _lowered(p: ParsedReference, reasons: Iterable[str]) -> ParsedReference:
    """``p`` with every field and the entry at most LOW, ``reasons`` added (values unchanged)."""
    extra = sorted(set(reasons))
    fields = []
    for f in p.fields:
        u = f.uncertainty
        conf = u.confidence if u.confidence.rank <= Confidence.LOW.rank else Confidence.LOW
        fields.append(
            replace(f, uncertainty=make_uncertainty(conf, sorted({*u.reasons, *extra}), u.alternatives))
        )
    u = p.uncertainty
    conf = u.confidence if u.confidence.rank <= Confidence.LOW.rank else Confidence.LOW
    return replace(
        p,
        fields=tuple(fields),
        uncertainty=make_uncertainty(conf, sorted({*u.reasons, *extra}), u.alternatives),
    )


def _with_reasons(p: ParsedReference, reasons: Iterable[str]) -> ParsedReference:
    u = p.uncertainty
    merged = sorted({*u.reasons, *reasons})
    if tuple(merged) == tuple(u.reasons):
        return p
    return replace(p, uncertainty=make_uncertainty(u.confidence, merged, u.alternatives))


def gate(
    parsed: ParsedReference,
    text: str,
    *,
    boundary: Confidence,
    split_reasons: tuple[str, ...],
    median_length: float,
    author_date: bool,
    style_weak: bool,
    parse_unstable: bool,
    style_contested: bool = False,
    title_in_emphasis: bool = False,
    unstable_title: bool = True,
    lines: Sequence[str] = (),
) -> GateResult:
    """The read tier of one reference (module docstring). ``text`` is the joined reference
    text, ``split_reasons`` the splitter's reasons for it; ``title_in_emphasis`` the result of
    :func:`emphasis_overlap` (documents only). A reference longer than the entry limit is
    unreadable at once: no cap and no other test is run on it (its text may be very long).
    ``lines`` are the reference's lines before joining (for :func:`line_start_head`).
    ``style_contested``: the list's style was detected below HIGH (:mod:`.caps`).
    ``unstable_title``: the readings of an unstable parse disagree on where the title ends in a
    way that leaves this title in doubt (``False`` when the other reading only runs the same
    title on into the next field)."""
    reasons = set(split_reasons)
    shape = shape_problem(text)
    if shape == "entry_too_long":
        reasons.add(shape)
        return GateResult(ReadTier.UNREADABLE, tuple(sorted(reasons)), _lowered(parsed, reasons))
    capped, cap_reasons = cap_reference(
        parsed, text, split_reasons=split_reasons, style_weak=style_weak, style_contested=style_contested
    )
    reasons.update(cap_reasons)
    hard: list[str] = []
    hard.extend(sorted(_DAMAGE_REASONS & reasons))
    if "segmentation_failed" in reasons:
        hard.append("segmentation_failed")
    if shape is not None:
        hard.append(shape)
    title = parsed.field("title")
    title_end = title.span[1] if title is not None and title.span is not None else 0
    if merged_suspected(text, median_length, author_date=author_date, title_end=title_end, lines=lines):
        hard.append("entry_merged_suspected")
    if hard:
        reasons.update(hard)
        return GateResult(ReadTier.UNREADABLE, tuple(sorted(reasons)), _lowered(capped, reasons))
    damage = _doi_damage(capped, text)
    if damage is not None:
        reasons.add(damage[0])
        capped = _doi_lowered(capped, *damage)
    if parse_unstable:
        reasons.add("parse_unstable")
        if author_date and unstable_title:
            # an author-year list: a reference that the second-best style reads with other
            # identity fields is not read (its title may be any of the readings)
            capped = _title_lowered(capped, "parse_unstable")
    if title_in_emphasis:
        reasons.add("title_overlaps_emphasis")
        capped = _title_lowered(capped, "title_overlaps_emphasis")
    readable = (
        boundary.rank >= Confidence.HIGH.rank
        and not style_weak
        and capped.uncertainty.confidence.rank >= Confidence.HIGH.rank
        and "style_undetected" not in capped.uncertainty.reasons
        and _identity_high(capped)
    )
    if readable:
        result = _with_reasons(capped, reasons)
        return GateResult(
            ReadTier.READABLE,
            tuple(sorted(reasons)),
            result,
            identity_high(result, ReadTier.READABLE),
        )
    if boundary.rank >= Confidence.HIGH.rank and _clean_doi(capped):
        return GateResult(ReadTier.IDENTIFIER_ONLY, tuple(sorted(reasons)), _with_reasons(capped, reasons))
    reasons.add("unparseable")
    return GateResult(ReadTier.UNREADABLE, tuple(sorted(reasons)), _lowered(capped, reasons))


def doi_only(result: GateResult) -> GateResult:
    """The cap of a list whose reference style is checked by DOI only
    (:data:`citeproof.formats.reflist.DOI_ONLY_STYLES`). A ``readable`` reference becomes
    ``identifier_only`` when its DOI is clean, else ``unreadable`` with every field lowered;
    both carry :data:`DOI_ONLY_REASON`, which makes the identity fields unreliable, so the
    reference is never searched by its title and never accused. Other tiers are kept (the cap
    only ever lowers), but they carry :data:`DOI_ONLY_REASON` too: a reference read
    ``identifier_only`` on its own is then reported like a capped one, and no detail of it is
    written into the corrected list."""
    reasons = tuple(sorted({*result.reasons, DOI_ONLY_REASON}))
    if result.tier is not ReadTier.READABLE:
        if reasons == result.reasons and DOI_ONLY_REASON in result.parsed.uncertainty.reasons:
            return result
        return GateResult(result.tier, reasons, _with_reasons(result.parsed, reasons))
    if _clean_doi(result.parsed):
        return GateResult(ReadTier.IDENTIFIER_ONLY, reasons, _with_reasons(result.parsed, reasons))
    return GateResult(ReadTier.UNREADABLE, reasons, _lowered(result.parsed, reasons))
