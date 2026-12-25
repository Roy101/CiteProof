"""Plain-text reference lists: pasted text, ``.txt`` files and Word/OpenDocument documents.

:func:`read_reference_list` is the ONE function that reads such a list; the parse stage, the
preview of the web and browser surfaces and ``citeproof extract`` all call it, so they can
never disagree. Steps (each in its own module, all pure and deterministic):

1. canonical form (:mod:`.canonical`): byte-order mark and CR/CRLF line ends removed;
2. line normalization (:mod:`.normalize`): headings, text before the list and web link labels
   dropped and reported, typographic spaces and bullets cleaned;
3. splitting into references (:mod:`.split`), each with a boundary confidence;
4. joining the lines of a reference (:mod:`citeproof.core.refparse.join`: de-hyphenation with
   the pinned word list, URL and DOI breaks with alternative readings);
5. style detection and parsing with the reference grammars (:mod:`citeproof.core.refparse`);
   a numbered list is detected with its labels as printed, as ``[n]`` and as ``n.`` (the
   numbering a word processor adds is the user's, not the style's) and the best-scoring form
   is read; it is read without labels only when an author-year style fits clearly better (by
   at least one point per reference). This rule was chosen by measurement on the development
   corpus, against three alternative ways of handling the labels;
6. a parse-stability check: the reference is read again in the second-best style; other
   identity fields make it ``parse_unstable`` (never accused);
7. confidence caps for printed shapes the grammars misread (:mod:`.caps`, lower only) and the
   read tier of every reference (:mod:`.gate`); a boundary found by the opening rule is raised
   to HIGH only when confirmed from both sides (:func:`_confirmed_boundaries`); for a Word or
   OpenDocument list the italic spans of the document are compared with the title
   (``title_overlaps_emphasis``, only ever lowering confidence).

The list is refused (``limit_exceeded``) before it is read further when it has more than
``max_chars`` characters or more than ``max_references`` references.
"""

from __future__ import annotations

import bisect
import dataclasses
import itertools
import re
import statistics
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.refparse.authors import ParsedReference
from citeproof.core.refparse.detect import (
    StyleDetection,
    detect_style,
    grammar_for,
    parse_reference,
    parse_reference_list,
)
from citeproof.core.refparse.join import (
    JoinDecision,
    JoinedText,
    WordList,
    join_lines,
    with_join_alternatives,
)
from citeproof.core.refparse.numeric import PlainText
from citeproof.core.refparse.reasons import DOI_ONLY_STYLES
from citeproof.formats.reflist.canonical import canonical_text
from citeproof.formats.reflist.caps_author_year import (
    NAME_FORM_REASON,
    RUNNING_HEADER_REASON,
    name_form_outliers,
    page_furniture_line,
    running_header_line,
)
from citeproof.formats.reflist.gate import GateResult, doi_only, emphasis_overlap, gate
from citeproof.formats.reflist.normalize import DroppedText, clean_text, normalize_list
from citeproof.formats.reflist.split import Segment, break_inside_word, cut_short, split_list
from citeproof.model.enums import Confidence, ReadTier

__all__ = [
    "DOI_ONLY_STYLES",
    "READ_AS_STYLES",
    "DroppedText",
    "ReflistEntry",
    "ReflistLimits",
    "ReflistReading",
    "limit_problem",
    "read_reference_list",
]

#: Styles a list may be read as (``input.reflist_style``) -> reference grammar style id.
READ_AS_STYLES: Final[dict[str, str]] = {
    "apa": "apa",
    "mla": "mla",
    "harvard": "harvard",
    "chicago": "chicago",
    "ieee": "ieee",
    "vancouver": "vancouver",
}


@dataclass(frozen=True, slots=True)
class ReflistLimits:
    max_references: int = 500
    max_chars: int = 200_000


@dataclass(frozen=True, slots=True)
class ReflistEntry:
    """One reference of the list.

    ``ordinal`` is 0-based in list order; ``line``/``end_line`` are 1-based lines and
    ``start``/``end`` code-point offsets of the reference in the canonical text, whose slice is
    ``raw_text``. ``text`` is the joined text the grammars read (with the printed label when
    the list is read as a numbered style), ``label`` the printed label (``[3]``, ``3.``) when
    the list is numbered, ``body_start`` the offset in ``text`` where the reference itself
    starts (after a label put in front of it). ``reasons`` are the splitter's, the caps' and
    the gate's reason codes; ``identity_fields_high`` says whether the identity fields may
    support an accusation."""

    ordinal: int
    line: int
    end_line: int
    start: int
    end: int
    raw_text: str
    text: str
    label: str | None
    boundary: Confidence
    tier: ReadTier
    reasons: tuple[str, ...]
    parsed: ParsedReference
    identity_fields_high: bool = False
    body_start: int = 0


@dataclass(frozen=True, slots=True)
class ReflistReading:
    """The result of :func:`read_reference_list`. ``strategy`` is the split reason code;
    ``style`` the grammar style used (``style_source`` says whether it was detected or chosen
    with ``read as``); ``limit_exceeded`` the refusal message when a limit was exceeded (then
    there are no entries)."""

    entries: tuple[ReflistEntry, ...] = ()
    dropped: tuple[DroppedText, ...] = ()
    strategy: str = "segmentation_failed"
    style: str | None = None
    style_source: Literal["detected", "read_as"] = "detected"
    detection: StyleDetection | None = None
    limit_exceeded: str | None = None
    chars: int = 0

    @property
    def tiers(self) -> dict[ReadTier, int]:
        counts: dict[ReadTier, int] = {}
        for e in self.entries:
            counts[e.tier] = counts.get(e.tier, 0) + 1
        return counts


@dataclass(frozen=True, slots=True)
class _Prepared:
    segment: Segment
    joined: JoinedText
    body: str
    labeled: str
    number: int


def _fold(text: str | None) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _identity(p: ParsedReference) -> tuple[str, str, str]:
    first = ""
    if p.authors is not None and p.authors.persons:
        person = p.authors.persons[0].person
        first = _fold(" ".join(x for x in (person.von, person.family, person.literal) if x))
    return _fold(p.value("title")), first, _fold(p.value("year"))


def _runs_on_past_stop(one: ParsedReference, other: ParsedReference) -> bool:
    """Is the title of ``other`` the title of ``one``, then a stop (``.``, ``?``, ``!``) and
    more text? A title that ends at a comma or inside a sentence is not covered."""
    a = (one.value("title") or "").strip()
    b = (other.value("title") or "").strip()
    if not a or len(b) <= len(a) + 2:
        return False
    head = a.rstrip(".?!")
    if not b.startswith(head):
        return False
    rest = b[len(head) :]
    return rest[:1] in {".", "?", "!"} and rest[1:2] == " "


#: Label forms a numbered list is also detected with: the printed numbering of a word
#: processor (``1.<TAB>``, ``(1)``) is the user's, not the reference style's.
_LABEL_FORMS: Final = ("[{}]", "{}.")


def _with_label(p: _Prepared, form: str | None) -> str:
    """The text the grammars read: the body, with the printed label (``form`` ``None``) or the
    label rewritten in ``form`` in front when the list is numbered."""
    if p.segment.label is None:
        return p.body
    if form is None:
        return p.labeled
    return f"{form.format(p.number)} {p.body}"


def _choose(prepared: Sequence[_Prepared], numbered: bool) -> tuple[StyleDetection, bool, str | None]:
    """The style detection for the list, whether labeled texts are parsed and the label form
    (``None``: as printed).

    An unnumbered list is detected on its texts. A numbered list is detected with its labels as
    printed, as ``[n]`` and as ``n.``; the form whose best style scores highest is kept (ties
    keep the printed form). The list is read without labels only when an author-year style fits
    better by at least one point per reference (a numbered author-year list)."""
    bodies = [p.body for p in prepared]
    by_body = detect_style(bodies)
    if not numbered:
        return by_body, False, None
    forms: tuple[str | None, ...] = (None, *_LABEL_FORMS)
    best_label: StyleDetection | None = None
    best_form: str | None = None
    best_score = -1
    for form in forms:
        det = detect_style([_with_label(p, form) for p in prepared])
        named = "style_undetected" not in det.reasons and bool(det.scores)
        score = det.scores[0].score if named else 0
        if best_label is None or score > best_score:
            best_label, best_form, best_score = det, form, score
    assert best_label is not None
    named_body = "style_undetected" not in by_body.reasons and bool(by_body.scores)
    if not named_body:
        return best_label, True, best_form
    if by_body.scores[0].score >= best_score + len(prepared):
        return by_body, False, None
    return best_label, True, best_form


def _label_number(label: str | None) -> int:
    """The number of a printed label (``[3]`` -> 3); 1 without a label."""
    digits = "".join(ch for ch in label or "" if ch.isdigit())
    return int(digits) if digits else 1


def _shifted(decisions: Sequence[JoinDecision], offset: int) -> tuple[JoinDecision, ...]:
    """The join decisions of a body re-anchored in the text that has the label in front."""
    if not offset:
        return tuple(decisions)
    return tuple(d.model_copy(update={"offset": d.offset + offset}) for d in decisions)


def _confirmed_boundaries(
    prepared: Sequence[_Prepared], gated: Callable[[int, Confidence, tuple[str, ...]], GateResult]
) -> list[tuple[Confidence, tuple[str, ...]]]:
    """The boundary confidence and split reasons of every reference.

    Boundaries found by the opening rule (S6) are MEDIUM. Such a reference is raised to HIGH
    only when it is confirmed from both sides: its own lines end like a reference and none of
    its later lines opens like one (:attr:`Segment.confirmable`), it would be read as
    ``readable``, and so would the references before and after it (the one before also ending
    like a reference). A raised reference is read and looked up, but it keeps
    ``entry_boundary_uncertain``, so it is never accused: in wrapped text a line cut inside a
    word cannot be told from a line wrapped at a space."""
    out = [(p.segment.boundary, p.segment.reasons) for p in prepared]
    if not any(p.segment.confirmable for p in prepared):
        return out
    readable = [
        "entry_split_by_opening" in p.segment.reasons
        and gated(i, Confidence.HIGH, p.segment.reasons).tier is ReadTier.READABLE
        for i, p in enumerate(prepared)
    ]
    last = len(prepared) - 1
    for i, p in enumerate(prepared):
        seg = p.segment
        if not (seg.confirmable and readable[i]):
            continue
        before = i == 0 or (readable[i - 1] and prepared[i - 1].segment.confirmable)
        after = i == last or readable[i + 1]
        if before and after:
            out[i] = (Confidence.HIGH, seg.reasons)
    return out


#: A note in brackets after a link (``[Accessed 3 May 2020]``), and the start of the last word
#: when it is an identifier or a link. Both are matched at one place only (linear time).
_TRAILING_NOTE_RE: Final = re.compile(r"\[[^\[\]]{0,40}\]\s*$")
_LINK_WORD_RE: Final = re.compile(r"(?:https?://|doi:|DOI|10\.[0-9]{4,9}/|arXiv:)", re.IGNORECASE)
_FINAL_STOPS: Final = (".", "?", "!", '"', "\u201d", "\u2019", ")", "]")


def _ends_with_link(tail: str) -> bool:
    note = _TRAILING_NOTE_RE.search(tail, max(0, len(tail) - 60))
    if note is not None:
        tail = tail[: note.start()].rstrip()
    last = tail.rsplit(None, 1)[-1] if tail else ""
    return _LINK_WORD_RE.match(last) is not None


def _final_stop_optional(bodies: Sequence[str]) -> bool:
    """Does the list print its references without a final full stop (Springer)? Only the
    references that do not end with an identifier or a link count (a style that ends a
    reference without a full stop still prints one before its DOI): True when at least three
    of them are read and fewer than one in four of them ends with a full stop, a question mark,
    a closing quote or a bracket."""
    ends: list[bool] = []
    for b in bodies:
        tail = b[-600:].rstrip()
        if not tail or _ends_with_link(tail):
            continue
        ends.append(tail.endswith(_FINAL_STOPS))
    return len(ends) >= 3 and sum(ends) * 4 < len(ends)


#: A lone surrogate (bytes a decoder kept with ``surrogateescape``, or an escape of a JSON
#: string): replaced by U+FFFD for reading, one code point for one, so offsets are kept. The
#: reference holding it is then unreadable (``text_encoding_damaged``).
_LONE_SURROGATE_RE: Final = re.compile("[\ud800-\udfff]")


def _refused(message: str, chars: int) -> ReflistReading:
    return ReflistReading(limit_exceeded=message, chars=chars)


def _too_many_chars(chars: int, limits: ReflistLimits) -> str:
    return (
        f"The list has {chars} characters; at most {limits.max_chars} are checked at once. "
        "Split it into parts and check each part."
    )


def _sent_chars(canon: str) -> int:
    """The characters of a list as the person sent it: the canonical form ends every list with
    one line end of its own, which is not counted against the limit."""
    return len(canon) - 1 if canon.endswith("\n") else len(canon)


def _too_many_references(count: int, limits: ReflistLimits) -> str:
    return (
        f"The list has {count} references; at most {limits.max_references} are checked "
        "at once. Split it into parts and check each part."
    )


def limit_problem(text: str, limits: ReflistLimits = ReflistLimits()) -> str | None:
    """The message :func:`read_reference_list` refuses ``text`` with when it is over
    ``limits`` (too many characters, or more references than allowed), else None. Only the
    canonical form, the line normalization and the splitter run (no parsing), so a form can
    refuse a long list at once, with the same words as the check."""
    canon = _LONE_SURROGATE_RE.sub("\ufffd", canonical_text(text))
    if _sent_chars(canon) > limits.max_chars:
        return _too_many_chars(_sent_chars(canon), limits)
    count = len(split_list(normalize_list(canon).lines).segments)
    return _too_many_references(count, limits) if count > limits.max_references else None


def _italic_spans(
    text: str, canon: str, emphasis: Sequence[tuple[int, int]] | None
) -> tuple[tuple[int, int], ...]:
    """``emphasis`` as sorted, disjoint spans of the canonical text (overlapping or touching
    runs merged); none when the canonical form moved characters other than a leading
    byte-order mark (line ends), so a span is never misplaced."""
    if not emphasis:
        return ()
    shift = len(text) - len(canon)
    if shift not in (0, 1) or (shift == 1 and not text.startswith("\ufeff")):
        return ()
    spans = sorted((a - shift, b - shift) for a, b in emphasis if 0 <= a - shift < b - shift <= len(canon))
    merged: list[tuple[int, int]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return tuple(merged)


def _italic_pieces(
    canon: str, italic: Sequence[tuple[int, int]], starts: Sequence[int], start: int, end: int
) -> list[str]:
    """The italic text inside ``[start, end)`` of the canonical text, each piece normalized as
    the lines are (:func:`~citeproof.formats.reflist.normalize.clean_text`), so the pieces are
    found in the text the grammars read whatever the Unicode form of the document. ``italic``
    is sorted and disjoint, ``starts`` its start offsets (binary search: linear overall)."""
    i = max(0, bisect.bisect_left(starts, start) - 1)
    pieces: list[str] = []
    while i < len(italic) and italic[i][0] < end:
        a, b = italic[i]
        if b > start:
            pieces.append(clean_text(canon[max(a, start) : min(b, end)]))
        i += 1
    return pieces


def read_reference_list(
    text: str,
    *,
    words: WordList,
    style: str = "detect",
    limits: ReflistLimits = ReflistLimits(),
    paragraphs: bool = False,
    emphasis: Sequence[tuple[int, int]] | None = None,
) -> ReflistReading:
    """Read a plain-text reference list (module docstring). ``words`` is the pinned
    de-hyphenation word list; ``style`` is ``detect`` or a key of :data:`READ_AS_STYLES`;
    ``paragraphs``: the lines are the paragraphs of a document; ``emphasis``: code-point spans
    ``[start, end)`` of ``text`` set in italics (documents only). Never raises."""
    canon = _LONE_SURROGATE_RE.sub("\ufffd", canonical_text(text))
    italic = _italic_spans(text, canon, emphasis)
    if _sent_chars(canon) > limits.max_chars:
        return _refused(_too_many_chars(_sent_chars(canon), limits), len(canon))
    norm = normalize_list(canon)
    seg = split_list(norm.lines, paragraphs=paragraphs)
    if len(seg.segments) > limits.max_references:
        return _refused(_too_many_references(len(seg.segments), limits), len(canon))
    if not seg.segments:
        return ReflistReading(dropped=norm.dropped, strategy=seg.strategy, chars=len(canon))
    prepared: list[_Prepared] = []
    for s in seg.segments:
        body_lines = s.body_lines
        doubts: set[str] = set()
        if any(break_inside_word(a, b, words) for a, b in itertools.pairwise(body_lines)):
            doubts.add("line_break_inside_word")
        if cut_short(body_lines[-1]):
            doubts.add("identifier_cut_short")
        doubts.update(ln.damage for ln in s.lines if ln.damage is not None)
        if doubts:
            s = dataclasses.replace(s, reasons=tuple(sorted({*s.reasons, *doubts})))
        joined = join_lines(body_lines, words)
        labeled = f"{s.label} {joined.text}" if s.label else joined.text
        prepared.append(_Prepared(s, joined, joined.text, labeled, _label_number(s.label)))
    numbered = seg.strategy == "entry_split_by_number"
    plain = PlainText(final_stop_optional=_final_stop_optional([p.body for p in prepared]))
    read_as = READ_AS_STYLES.get(style)
    detection: StyleDetection | None
    if read_as is not None:
        detection = None
        use_labels = numbered and grammar_for(read_as).family != "author-year"
        texts = [p.labeled if use_labels else p.body for p in prepared]
        parsed_all = parse_reference_list(texts, read_as, plain=plain)
        style_id = read_as
        author_date = grammar_for(read_as).family == "author-year"
        style_weak = False
        style_contested = False
        second: str | None = None
    else:
        detection, use_labels, form = _choose(prepared, numbered)
        texts = [_with_label(p, form) if use_labels else p.body for p in prepared]
        parsed_all = parse_reference_list(texts, detection, plain=plain)
        style_id = detection.style
        author_date = detection.family == "author-year"
        style_weak = (
            detection.confidence.rank < Confidence.MEDIUM.rank or "style_undetected" in detection.reasons
        )
        second = detection.scores[1].style if len(detection.scores) > 1 else None
        style_contested = detection.confidence.rank < Confidence.HIGH.rank
    # a download banner or a footer DOI line copied inside a reference, in any style
    # (:func:`~citeproof.formats.reflist.caps_author_year.page_furniture_line`)
    prepared = [
        dataclasses.replace(
            p,
            segment=dataclasses.replace(
                p.segment, reasons=tuple(sorted({*p.segment.reasons, RUNNING_HEADER_REASON}))
            ),
        )
        if page_furniture_line(p.segment.body_lines)
        else p
        for p in prepared
    ]
    if author_date:
        # a page header or footer copied inside a reference of an author-year list
        # (:func:`~citeproof.formats.reflist.caps_author_year.running_header_line`)
        prepared = [
            dataclasses.replace(
                p,
                segment=dataclasses.replace(
                    p.segment, reasons=tuple(sorted({*p.segment.reasons, RUNNING_HEADER_REASON}))
                ),
            )
            if running_header_line(p.segment.body_lines)
            else p
            for p in prepared
        ]
        # a reference that breaks the compact name form of its list
        # (:func:`~citeproof.formats.reflist.caps_author_year.name_form_outliers`)
        outliers = name_form_outliers([p.body for p in prepared], parsed_all)
        prepared = [
            dataclasses.replace(
                p,
                segment=dataclasses.replace(
                    p.segment, reasons=tuple(sorted({*p.segment.reasons, NAME_FORM_REASON}))
                ),
            )
            if outlier
            else p
            for p, outlier in zip(prepared, outliers, strict=True)
        ]
    lengths = [len(t) for t in texts]
    median = float(statistics.median(lengths)) if lengths else 0.0
    readings: list[tuple[ParsedReference, bool, bool, bool]] = []
    italic_starts = [a for a, _ in italic]
    for p, t, parsed in zip(prepared, texts, parsed_all, strict=True):
        offset = len(t) - len(p.body)
        parsed2, _ = with_join_alternatives(parsed, t, _shifted(p.joined.decisions, offset))
        unstable = False
        unstable_title = False
        if second is not None:
            again = parse_reference(t, second, plain=plain)
            one, other = _identity(parsed2), _identity(again)
            unstable = other != one
            # the second-best style only reads the same title on across its closing stop into
            # the next field (``Title. Journal``): the title of this reading is not in doubt
            unstable_title = unstable and not (other[1:] == one[1:] and _runs_on_past_stop(parsed2, again))
        lines = p.segment.lines
        start, end = lines[0].start, lines[-1].end
        pieces = _italic_pieces(canon, italic, italic_starts, start, end) if italic else []
        in_emphasis = bool(pieces) and emphasis_overlap(parsed2, t, pieces)
        readings.append((parsed2, unstable, unstable_title, in_emphasis))

    def gated(i: int, boundary: Confidence, reasons: tuple[str, ...]) -> GateResult:
        parsed2, unstable, unstable_title, in_emphasis = readings[i]
        return gate(
            parsed2,
            texts[i],
            boundary=boundary,
            split_reasons=reasons,
            median_length=median,
            author_date=author_date,
            style_weak=style_weak,
            style_contested=style_contested,
            parse_unstable=unstable,
            title_in_emphasis=in_emphasis,
            unstable_title=unstable_title,
            lines=prepared[i].segment.body_lines,
        )

    boundaries = _confirmed_boundaries(prepared, gated)
    entries: list[ReflistEntry] = []
    for ordinal, (p, t) in enumerate(zip(prepared, texts, strict=True)):
        boundary, reasons = boundaries[ordinal]
        result = gated(ordinal, boundary, reasons)
        if style_id in DOI_ONLY_STYLES:
            result = doi_only(result)
        lines = p.segment.lines
        start, end = lines[0].start, lines[-1].end
        entries.append(
            ReflistEntry(
                ordinal=ordinal,
                line=lines[0].number,
                end_line=lines[-1].number,
                start=start,
                end=end,
                raw_text=canon[start:end],
                text=t,
                label=p.segment.label,
                boundary=boundary,
                tier=result.tier,
                reasons=result.reasons,
                parsed=result.parsed,
                identity_fields_high=result.identity_fields_high,
                body_start=len(t) - len(p.body),
            )
        )
    return ReflistReading(
        entries=tuple(entries),
        dropped=norm.dropped,
        strategy=seg.strategy,
        style=style_id,
        style_source="read_as" if read_as is not None else "detected",
        detection=detection,
        chars=len(canon),
    )
