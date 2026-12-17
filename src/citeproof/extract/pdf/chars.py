"""CharNormalizer: accent composition, ligature expansion, (cid:N) -> U+FFFD with diagnostics, NFC.

Input is one :class:`~citeproof.extract.pdf.raw.RawPage`; output is a :class:`CharPage` whose
glyphs are ready for word building:

* **Hidden text.** A glyph outside the clipping path in force (reason ``outside_clip_path``
  from the reader) or wholly outside the visible page box is not on the printed page and is
  left out: an included PDF figure often carries the rest of its source page as clipped
  text, and citations or entries read from it would not be printed anywhere.
* **Text frame.** A page whose text was set upright and then turned by ``/Rotate`` (a
  landscape page holding the reference list, for example) shows its glyphs as non-upright
  in the visible frame. When most glyphs of such a page are non-upright, the page rotation
  is undone, so the layout pipeline sees ordinary left-to-right lines. Every glyph keeps
  its visible-frame box in :attr:`Char.region` for reporting.
* **Accent composition.** TeX fonts in the OT1 encoding draw an accented letter as the base
  glyph plus a separate spacing accent (``Mu¨ller``). Each accent is attached to the letter
  it overlaps most on the same text line and the pair is NFC-composed (``Müller``). Nested
  accents (``\\~{\\^e}``) are applied innermost first. The OT1 stroke glyph that builds
  ``Ł``/``ł`` from ``L``/``l`` is handled the same way.
* **Ligatures.** Alphabetic presentation forms (``ﬁ``, ``ﬄ``, ...) are expanded with NFKC;
  a presentation form that NFKC cannot decompose keeps its code point and gets the reason
  ``ligature_unmapped``.
* **Unmapped glyphs.** pdfminer reports a glyph without a Unicode mapping as ``(cid:N)``.
  It becomes U+FFFD with the reason ``cid_glyph_unmapped`` and is counted in the page
  diagnostic ``pdf.cid_glyph_unmapped``.

All arithmetic is on integer centipoints, and every collection is ordered by the glyphs'
content-stream index, so the result is a deterministic function of the ``RawPage``.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from citeproof.core.diagnostics import diagnostic
from citeproof.core.refparse.reasons import checked_reasons
from citeproof.extract.pdf.raw import RawChar, RawPage, RawPdf
from citeproof.model.fields import Diagnostic
from citeproof.model.location import BBox, SourceLocation

__all__ = [
    "LIGATURES",
    "REPLACEMENT_CHARACTER",
    "SPACING_ACCENTS",
    "Char",
    "CharPage",
    "FrameTransform",
    "Rect",
    "expand_ligatures",
    "font_base_name",
    "is_hidden",
    "normalize_chars",
    "normalize_page",
]

REPLACEMENT_CHARACTER: Final[str] = "\ufffd"

#: Spacing accents drawn as separate glyphs, mapped to the combining mark they stand for.
SPACING_ACCENTS: Final[dict[str, str]] = {
    "\u00a8": "\u0308",  # diaeresis
    "\u00b4": "\u0301",  # acute
    "`": "\u0300",  # grave (OT1 draws the grave accent with the backquote slot)
    "\u02cb": "\u0300",  # modifier grave
    "\u02c6": "\u0302",  # circumflex
    "^": "\u0302",
    "\u02dc": "\u0303",  # tilde
    "~": "\u0303",
    "\u00b8": "\u0327",  # cedilla
    "\u02c7": "\u030c",  # caron
    "\u02d8": "\u0306",  # breve
    "\u02da": "\u030a",  # ring above
    "\u02d9": "\u0307",  # dot above
    "\u02dd": "\u030b",  # double acute
    "\u00af": "\u0304",  # macron
    "\u02c9": "\u0304",  # modifier macron
    "\u02db": "\u0328",  # ogonek
}

#: Latin ligature presentation forms and their letter sequences (U+FB00..U+FB06).
LIGATURES: Final[dict[str, str]] = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\ufb05": "st",
    "\ufb06": "st",
}

#: Dotless letters TeX uses as accent bases (``\\'{\\i}``); composed with their dotted form.
_DOTLESS: Final[dict[str, str]] = {"\u0131": "i", "\u0237": "j"}

#: OT1 slot 32 of the Computer Modern text fonts is the stroke that turns L/l into Ł/ł.
_OT1_STROKE_CID: Final[str] = "(cid:32)"
_OT1_STROKE_BASES: Final[dict[str, str]] = {"L": "\u0141", "l": "\u0142"}
_OT1_TEXT_FONT_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:CM(?:R|BX|B|TI|SL|SS|SSBX|SSI|CSC|U|BXTI|BXSL|DUNH|FIB|FI)\d+|SFRM|SFBX|SFTI|SFSL)", re.ASCII
)

_CID_RE: Final[re.Pattern[str]] = re.compile(r"\(cid:\d+\)", re.ASCII)

#: Glyphs within this many stream positions of an accent are candidate bases.
_ACCENT_WINDOW: Final[int] = 3
#: An accent attaches when it horizontally overlaps the base by >= 40% of its own width ...
_ACCENT_MIN_OVERLAP_PCT: Final[int] = 40
#: ... and the two baselines differ by at most 60% of the base's font size.
_ACCENT_MAX_BASELINE_PCT: Final[int] = 60


def font_base_name(font: str) -> str:
    """The PDF font name without its subset prefix (``ABCDEF+CMR10`` -> ``CMR10``)."""
    head, sep, tail = font.partition("+")
    if sep and len(head) == 6 and head.isalpha() and head.isupper():
        return tail
    return font


def expand_ligatures(text: str) -> tuple[str, bool]:
    """Expand alphabetic presentation forms; returns ``(text, unmapped)``.

    ``unmapped`` is true when a presentation form (U+FB00..U+FB4F) had no decomposition.
    """
    out: list[str] = []
    unmapped = False
    for ch in text:
        if ch in LIGATURES:
            out.append(LIGATURES[ch])
        elif "ﬀ" <= ch <= "ﭏ":
            decomposed = unicodedata.normalize("NFKC", ch)
            if decomposed == ch:
                unmapped = True
            out.append(decomposed)
        else:
            out.append(ch)
    return "".join(out), unmapped


@dataclass(frozen=True, slots=True)
class Rect:
    """An axis-aligned rectangle in signed centipoints (top-left origin)."""

    x0: int
    top: int
    x1: int
    bottom: int

    def union(self, other: Rect) -> Rect:
        return Rect(
            min(self.x0, other.x0),
            min(self.top, other.top),
            max(self.x1, other.x1),
            max(self.bottom, other.bottom),
        )

    def to_bbox(self) -> BBox:
        return BBox(x0=self.x0, top=self.top, x1=self.x1, bottom=self.bottom)

    @staticmethod
    def union_all(rects: Iterable[Rect]) -> Rect:
        it = iter(rects)
        try:
            acc = next(it)
        except StopIteration:
            raise ValueError("union of no rectangles") from None
        for r in it:
            acc = acc.union(r)
        return acc


@dataclass(frozen=True, slots=True)
class FrameTransform:
    """Maps the visible page frame to the text frame used by layout analysis.

    ``rotation`` is the clockwise angle by which the page content was turned for display
    (``/Rotate``); the transform turns it back. ``width``/``height`` are the visible-frame
    dimensions.
    """

    rotation: int
    width: int
    height: int

    @property
    def text_width(self) -> int:
        return self.height if self.rotation in (90, 270) else self.width

    @property
    def text_height(self) -> int:
        return self.width if self.rotation in (90, 270) else self.height

    def point(self, x: int, y: int) -> tuple[int, int]:
        """A visible-frame point ``(x, top)`` in the text frame."""
        if self.rotation == 90:
            return y, self.width - x
        if self.rotation == 180:
            return self.width - x, self.height - y
        if self.rotation == 270:
            return self.height - y, x
        return x, y

    def rect(self, r: Rect) -> Rect:
        """A visible-frame rectangle in the text frame."""
        ax, ay = self.point(r.x0, r.top)
        bx, by = self.point(r.x1, r.bottom)
        return Rect(min(ax, bx), min(ay, by), max(ax, bx), max(ay, by))


@dataclass(frozen=True, slots=True)
class Char:
    """One normalized glyph in the text frame.

    ``index`` is the content-stream index of the (base) glyph; ``region`` is its box in the
    visible page frame (the union with any accent glyphs composed into it). ``size`` is the
    font size in centipoints, measured perpendicular to the text direction. ``upright`` is
    true when the glyph reads left to right in the text frame.
    """

    page: int
    index: int
    text: str
    font: str
    size: int
    x0: int
    top: int
    x1: int
    bottom: int
    upright: bool
    region: Rect
    reasons: tuple[str, ...] = ()

    @property
    def rect(self) -> Rect:
        return Rect(self.x0, self.top, self.x1, self.bottom)

    @property
    def is_space(self) -> bool:
        return self.text.isspace()


@dataclass(frozen=True, slots=True)
class CharPage:
    """The normalized glyphs of one page and its text-frame geometry."""

    number: int
    label: str | None
    width: int  # text frame
    height: int  # text frame
    transform: FrameTransform
    chars: tuple[Char, ...]
    cid_unmapped: int = 0
    accents_composed: int = 0
    diagnostics: tuple[Diagnostic, ...] = ()

    @property
    def rotation(self) -> int:
        return self.transform.rotation


def _text_rotation(page: RawPage) -> int:
    """The rotation to undo: the page's ``/Rotate`` when most visible glyphs are non-upright."""
    if page.rotation == 0:
        return 0
    ink = [c for c in page.chars if not c.text.isspace()]
    if not ink:
        return 0
    non_upright = sum(1 for c in ink if not c.upright)
    return page.rotation if 2 * non_upright > len(ink) else 0


@dataclass(slots=True)
class _Work:
    """Mutable working copy of one glyph during composition."""

    index: int
    text: str
    font: str
    size: int
    rect: Rect
    region: Rect
    upright: bool
    reasons: set[str]
    marks: list[tuple[int, str]]  # (stream index of the accent glyph, combining mark)


def _to_work(c: RawChar, tf: FrameTransform) -> _Work:
    region = Rect(c.x0, c.top, c.x1, c.bottom)
    if tf.rotation == 0:
        return _Work(c.index, c.text, c.font, c.size, region, region, c.upright, set(c.reasons), [])
    rect = tf.rect(region)
    # In the text frame the glyph height (perpendicular to the baseline) is the font size
    # pdfminer reports for upright text; for a turned page it reports the advance instead.
    size = rect.bottom - rect.top
    return _Work(c.index, c.text, c.font, size, rect, region, not c.upright, set(c.reasons), [])


def _overlap(a: Rect, b: Rect) -> int:
    return min(a.x1, b.x1) - max(a.x0, b.x0)


def _best_base(work: Sequence[_Work], i: int, accept: frozenset[str] | None = None) -> int | None:
    """Stream position of the letter that accent ``work[i]`` overlaps most, or ``None``."""
    acc = work[i]
    width = acc.rect.x1 - acc.rect.x0
    best: int | None = None
    best_overlap = 0
    for j in range(max(0, i - _ACCENT_WINDOW), min(len(work), i + _ACCENT_WINDOW + 1)):
        if j == i:
            continue
        b = work[j]
        if b.text in SPACING_ACCENTS or not b.text.isalpha() or b.upright != acc.upright:
            continue
        if accept is not None and b.text not in accept:
            continue
        if 100 * abs(b.rect.bottom - acc.rect.bottom) > _ACCENT_MAX_BASELINE_PCT * max(b.size, 1):
            continue
        ov = _overlap(acc.rect, b.rect)
        if ov > best_overlap:  # strict: the earliest of equal overlaps wins
            best, best_overlap = j, ov
    if best is None or 100 * best_overlap < _ACCENT_MIN_OVERLAP_PCT * max(width, 1):
        return None
    return best


def _compose(work: list[_Work]) -> tuple[list[_Work], int]:
    """Attach spacing accents (and the OT1 stroke) to their base letters."""
    drop: set[int] = set()
    target: dict[int, int] = {}
    for i, w in enumerate(work):
        if w.text in SPACING_ACCENTS:
            j = _best_base(work, i)
            if j is not None:
                target[i] = j
        elif w.text == _OT1_STROKE_CID and _OT1_TEXT_FONT_RE.match(font_base_name(w.font)):
            j = _best_base(work, i, frozenset(_OT1_STROKE_BASES))
            if j is not None:
                work[j].text = _OT1_STROKE_BASES[work[j].text]
                work[j].region = work[j].region.union(w.region)
                drop.add(i)
    # A nested accent (``\\~{\\^e}``) is drawn just before the inner accent and may sit beside
    # the letter rather than over it: it follows the inner accent to the same base.
    for i in range(len(work) - 2, -1, -1):
        if work[i].text in SPACING_ACCENTS and i not in target and (i + 1) in target:
            nxt = work[i + 1]
            gap = nxt.rect.x0 - work[i].rect.x1
            if nxt.text in SPACING_ACCENTS and 100 * gap <= _ACCENT_MAX_BASELINE_PCT * max(nxt.size, 1):
                target[i] = target[i + 1]
    for i in sorted(target):
        j = target[i]
        work[j].marks.append((work[i].index, SPACING_ACCENTS[work[i].text]))
        work[j].region = work[j].region.union(work[i].region)
        # the composed glyph covers the accent's advance too, so no gap opens in the word
        work[j].rect = Rect(
            min(work[j].rect.x0, work[i].rect.x0),
            work[j].rect.top,
            max(work[j].rect.x1, work[i].rect.x1),
            work[j].rect.bottom,
        )
        drop.add(i)
    composed = 0
    for w in work:
        if not w.marks:
            continue
        base = _DOTLESS.get(w.text, w.text)
        # Nested TeX accents are drawn outermost first, so the innermost mark is the one
        # drawn last before the base (or first after it): apply marks in reverse stream order
        # for marks before the base, then marks after the base in stream order.
        before = sorted((m for m in w.marks if m[0] < w.index), reverse=True)
        after = sorted(m for m in w.marks if m[0] > w.index)
        w.text = unicodedata.normalize("NFC", base + "".join(m for _, m in before + after))
        composed += len(w.marks)
    return [w for k, w in enumerate(work) if k not in drop], composed


def _finish_text(w: _Work) -> int:
    """Map ``(cid:N)``, expand ligatures and NFC-normalize; returns the number of cid glyphs."""
    cids = 0
    text = w.text
    if _CID_RE.search(text):
        text, cids = _CID_RE.subn(REPLACEMENT_CHARACTER, text)
        w.reasons.add("cid_glyph_unmapped")
    text, unmapped = expand_ligatures(text)
    if unmapped:
        w.reasons.add("ligature_unmapped")
    w.text = unicodedata.normalize("NFC", text)
    return cids


#: A glyph box must lie this far (centipoints) beyond the visible page box to count as unseen.
_HIDDEN_MARGIN: Final[int] = 100


def is_hidden(c: RawChar, width: int, height: int) -> bool:
    """Is ``c`` not visible: outside the clipping path, or wholly outside the page box?

    Such glyphs are in the content stream but not on the printed page (the rest of an
    included PDF page around a figure, text beyond the CropBox), so they are not read. A
    glyph that only straddles the page edge is kept.
    """
    if "outside_clip_path" in c.reasons:
        return True
    if "outside_page_box" not in c.reasons:
        return False
    m = _HIDDEN_MARGIN
    return c.x1 < -m or c.bottom < -m or c.x0 > width + m or c.top > height + m


def normalize_page(page: RawPage) -> CharPage:
    """Normalize the glyphs of one page (see the module docstring).

    Glyphs that are not visible (:func:`is_hidden`) are left out.
    """
    tf = FrameTransform(page.rotation if _text_rotation(page) else 0, page.width, page.height)
    work = [_to_work(c, tf) for c in page.chars if not is_hidden(c, page.width, page.height)]
    work, composed = _compose(work)
    cids = 0
    chars: list[Char] = []
    for w in work:
        cids += _finish_text(w)
        if not w.text:
            continue
        chars.append(
            Char(
                page=page.number,
                index=w.index,
                text=w.text,
                font=w.font,
                size=w.size,
                x0=w.rect.x0,
                top=w.rect.top,
                x1=w.rect.x1,
                bottom=w.rect.bottom,
                upright=w.upright,
                region=w.region,
                reasons=checked_reasons(w.reasons),
            )
        )
    diags: list[Diagnostic] = []
    if cids:
        diags.append(
            diagnostic(
                "pdf.cid_glyph_unmapped",
                {"count": str(cids), "page": str(page.number)},
                SourceLocation(pdf_page=page.number, page_label=page.label),
            )
        )
    return CharPage(
        number=page.number,
        label=page.label,
        width=tf.text_width,
        height=tf.text_height,
        transform=tf,
        chars=tuple(chars),
        cid_unmapped=cids,
        accents_composed=composed,
        diagnostics=tuple(diags),
    )


def normalize_chars(raw: RawPdf) -> tuple[CharPage, ...]:
    """:func:`normalize_page` for every read page, in page order."""
    return tuple(normalize_page(p) for p in raw.pages)
