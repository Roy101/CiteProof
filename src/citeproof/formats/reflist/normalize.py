# Typographic spaces, ligatures and bullets are the subject matter of this module.
# ruff: noqa: RUF001, RUF002
"""Line normalization of a plain-text reference list, before it is split into references.

Every line keeps its number in the canonical text (:mod:`citeproof.formats.reflist.canonical`)
and its offsets there, so a reference can always be shown where the user wrote it. Text is
only ever *removed* here for one of these reasons, and every removal is reported (rule
CP-EXT-007, reason codes in parentheses), never silent:

* a heading line such as ``References``, ``Bibliography``, ``Works Cited`` or ``Literatur``
  (``reference_heading_stripped``);
* the text before the first such heading, when the paste starts with other text (an essay
  pasted with its reference list) (``leading_text_dropped``);
* link labels that web pages put after each reference, such as ``[Google Scholar]``,
  ``[CrossRef]``, ``[PubMed]`` or ``View Article`` (``web_link_label_removed``);
* control characters: C0 and C1 controls (not tab, vertical tab and form feed, read as spaces),
  bidirectional embeddings, overrides and isolates (U+202A-U+202E, U+2066-U+2069), the direction
  marks U+200E, U+200F and U+061C (``normalize.direction_marks@2``: the corrected list copies a
  reference's own text, so a reference holding them is left exactly as pasted) and the
  noncharacters U+FFFE and U+FFFF (``invisible_control_characters``). They can make the text
  display differently from what is read (an identifier shown reversed), so the line is also
  marked (:attr:`SourceLine.damage`) and its reference is never read (unreadable: reported,
  never looked up, never accused).

A line holding U+FFFD (a character the decoder could not read, or a lone surrogate replaced
by the reader) keeps its text and is marked ``text_encoding_damaged`` the same way.

Within a line: Unicode NFC; non-breaking and other typographic spaces become a space; zero-width
characters and a soft hyphen inside the line are
dropped (a soft hyphen at the end of a line is kept for the joiner); the ligatures ``ﬁ ﬂ ﬀ ﬃ ﬄ``
are spelled out; a list bullet at the start of the line (``•``, ``▪``, ``◦``, ``‣``, ``·``, or a
hyphen, asterisk or en dash followed by a space) is dropped, except that a hyphen or en dash is
kept when the line before ends in the middle of a sentence (a word in lower case, a comma or a
semicolon): a wrapped line then begins with a dash of the text (``the patient`` / ``– the
risks``, rule ``reflist.dash_continuation@1``); runs of white space become one
space. The leading white space of the line is kept as its ``indent`` (hanging indents). Pure and
deterministic.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Final

__all__ = [
    "DroppedText",
    "NormalizedList",
    "SourceLine",
    "clean_text",
    "is_reference_heading",
    "normalize_list",
]

_SPACES: Final = dict.fromkeys(
    map(ord, "\t              　"),
    " ",
)
_ZERO_WIDTH: Final = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)
#: Control characters removed from a line and reported; the line is marked (module docstring).
_CONTROL_RE: Final = re.compile(
    "[\x00-\x08\x0e-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ufffe\uffff]"
)
_REPLACEMENT: Final = "\ufffd"
_LIGATURES: Final = {
    ord("ﬀ"): "ff",
    ord("ﬁ"): "fi",
    ord("ﬂ"): "fl",
    ord("ﬃ"): "ffi",
    ord("ﬄ"): "ffl",
}
_SOFT_HYPHEN: Final = "­"
_BULLET_RE: Final = re.compile(r"^(?:[•▪◦‣·]\s*|[-*–]\s+)")
_MARK_BULLET_RE: Final = re.compile(r"^(?:[•▪◦‣·]\s*|\*\s+)")
_SPACE_RUN_RE: Final = re.compile(r"\s+")

#: Link labels of web pages (PubMed Central, publishers) copied along with the references.
_WEB_LABEL_RE: Final = re.compile(
    r"\s*\[(?:Google Scholar|Cross[Rr]ef|PubMed|PMC free article|Ref list|Web of Science|"
    r"Scopus|Green Version|Free Full Text)\]"
    r"|\s*\bView Article\b"
)

#: Headings of a reference list (compared case-folded, without numbering and a final colon).
_HEADINGS: Final = frozenset(
    {
        "references",
        "reference list",
        "references cited",
        "references and notes",
        "notes and references",
        "list of references",
        "cited works",
        "bibliography",
        "selected bibliography",
        "works cited",
        "works consulted",
        "literature",
        "literature cited",
        "cited literature",
        "literatur",
        "literaturverzeichnis",
        "literaturangaben",
        "quellen",
        "quellenverzeichnis",
        "referências",
        "referências bibliográficas",
        "bibliografie",
        "sources",
        "références",
        "bibliographie",
        "referencias",
        "bibliografía",
        "bibliografia",
        "riferimenti bibliografici",
    }
)
_HEADING_NUMBER_RE: Final = re.compile(r"^(?:#+\s*)?(?:(?:[0-9]+|[IVXLC]+)[.)]?\s+)?")
_SNIPPET: Final = 120


@dataclass(frozen=True, slots=True)
class SourceLine:
    """One line of the list: ``number`` (1-based) and ``[start, end)`` code-point offsets of
    the line in the canonical text, its normalized ``text`` (empty for a blank or dropped
    line) and its leading white space width ``indent`` (a tab counts 4)."""

    number: int
    start: int
    end: int
    text: str
    indent: int = 0
    damage: str | None = None

    @property
    def blank(self) -> bool:
        return not self.text


@dataclass(frozen=True, slots=True)
class DroppedText:
    """Text that was not read as references: lines ``line``..``end_line``, the reason code and
    the start of the text (at most 120 characters)."""

    line: int
    end_line: int
    reason: str
    text: str


@dataclass(frozen=True, slots=True)
class NormalizedList:
    lines: tuple[SourceLine, ...]
    dropped: tuple[DroppedText, ...] = ()


def _snippet(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _SNIPPET else text[: _SNIPPET - 3].rstrip() + "..."


def is_reference_heading(text: str) -> bool:
    """True for a line that is only a reference-list heading (``References``, ``7. Bibliography``,
    ``WORKS CITED:``)."""
    t = " ".join(text.split()).strip()
    if not t or len(t) > 40:
        return False
    t = _HEADING_NUMBER_RE.sub("", t).rstrip(":").strip().casefold()
    return t in _HEADINGS


def _indent(raw: str) -> int:
    width = 0
    for ch in raw:
        if ch == "\t":
            width += 4
        elif ch.isspace():
            width += 1
        else:
            break
    return width


def _clean(raw: str, *, keep_dash: bool = False) -> str:
    text = unicodedata.normalize("NFC", raw)
    text = text.translate(_ZERO_WIDTH).translate(_SPACES).translate(_LIGATURES)
    text = text.strip()
    if _SOFT_HYPHEN in text[:-1]:
        text = text[:-1].replace(_SOFT_HYPHEN, "") + text[-1]
    text = (_MARK_BULLET_RE if keep_dash else _BULLET_RE).sub("", text)
    return _SPACE_RUN_RE.sub(" ", text).strip()


def _mid_sentence(previous: str) -> bool:
    """True when a line ends in the middle of a sentence: with a comma, a semicolon or a word in
    lower case that is not part of a web address."""
    words = previous.split()
    if not words:
        return False
    last = words[-1]
    return last[-1] in ",;" or (last.isalpha() and last.islower())


def clean_text(raw: str) -> str:
    """``raw`` normalized as the text of a line is (module docstring: NFC, spaces, zero-width
    characters, ligatures, control characters), for comparing a piece of the canonical text
    (an italic run of a document) with the text the grammars read."""
    return _clean(_CONTROL_RE.sub("", raw))


def normalize_list(text: str) -> NormalizedList:
    """Normalize the lines of a canonical list text (module docstring)."""
    raw_lines = text.split("\n")
    lines: list[SourceLine] = []
    dropped: list[DroppedText] = []
    offset = 0
    for number, raw in enumerate(raw_lines, start=1):
        start, end = offset, offset + len(raw)
        offset = end + 1
        damage: str | None = None
        controls = _CONTROL_RE.findall(raw)
        if controls:
            raw_clean = _CONTROL_RE.sub("", raw)
            shown = " ".join(sorted({f"U+{ord(ch):04X}" for ch in controls}))
            dropped.append(DroppedText(number, number, "invisible_control_characters", _snippet(shown)))
            damage = "invisible_control_characters"
        else:
            raw_clean = raw
        previous = lines[-1].text if lines else ""
        cleaned = _clean(raw_clean, keep_dash=_mid_sentence(previous))
        if _REPLACEMENT in cleaned:
            damage = "text_encoding_damaged"
        if cleaned and _WEB_LABEL_RE.search(cleaned):
            removed = " ".join(m.group(0).strip() for m in _WEB_LABEL_RE.finditer(cleaned))
            cleaned = _SPACE_RUN_RE.sub(" ", _WEB_LABEL_RE.sub("", cleaned)).strip()
            dropped.append(DroppedText(number, number, "web_link_label_removed", _snippet(removed)))
        lines.append(
            SourceLine(
                number, start, end, cleaned, _indent(raw) if cleaned else 0, damage if cleaned else None
            )
        )
    headings = [i for i, ln in enumerate(lines) if ln.text and is_reference_heading(ln.text)]
    if headings:
        first = headings[0]
        before = [ln for ln in lines[:first] if ln.text]
        if before:
            dropped.append(
                DroppedText(
                    before[0].number,
                    before[-1].number,
                    "leading_text_dropped",
                    _snippet(" ".join(ln.text for ln in before)),
                )
            )
            for i in range(first):
                lines[i] = SourceLine(lines[i].number, lines[i].start, lines[i].end, "")
        for i in headings:
            ln = lines[i]
            dropped.append(DroppedText(ln.number, ln.number, "reference_heading_stripped", _snippet(ln.text)))
            lines[i] = SourceLine(ln.number, ln.start, ln.end, "")
    dropped.sort(key=lambda d: (d.line, d.end_line, d.reason))
    return NormalizedList(tuple(lines), tuple(dropped))
