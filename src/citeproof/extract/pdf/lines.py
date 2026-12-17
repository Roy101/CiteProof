"""Baseline line building, superscript tagging.

:func:`build_lines` turns the words of one layout region (a column, a spanning segment or a
single-column band) into text lines (research note 08 section 2.4):

* The dominant size is the most common word size, weighted by glyph count. Words larger
  than ``sup_size_pct`` (85 %) of it are clustered into lines by baseline
  within ``line_tolerance`` (2 pt), or by a vertical overlap of at least 60 % (fonts with
  different descents, such as a CJK font beside a Latin one, share one line).
* Smaller words attach to the line whose vertical span contains their baseline. They are
  tagged as superscripts when their baseline is raised by at least ``sup_rise`` (1 pt) and
  written as ``^{...}`` in the line text, so citation patterns can see them. Small words
  that fit no line (a footnote, a caption in a smaller size) form their own lines.
* Inside a line, words are ordered by ``(x0, index)``. Adjacent words separated by less
  than 0.12 x the size (or overlapping, as kerned logo letters do) are joined without a
  space: they were split only by a font or size change.
* A line set mainly in a math font (``CMMI``, ``CMSY``, ``CMEX``, ``MSBM``, ...) is flagged
  :attr:`Line.math`, so later stages can skip display equations.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Final

from citeproof.core.refparse.reasons import checked_reasons
from citeproof.extract.pdf.chars import Rect, font_base_name
from citeproof.extract.pdf.words import Word

__all__ = [
    "LINE_DEFAULTS",
    "MATH_FONT_RE",
    "Line",
    "LineConfig",
    "build_lines",
    "dominant_size",
    "is_math_font",
    "line_sort_key",
]

#: Math font families of TeX and common publisher fonts (matched against the base name).
MATH_FONT_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:CMMI|CMMIB|CMSY|CMBSY|CMEX|MSAM|MSBM|EUFM|EUFB|EUSM|EUSB|EURM|EURB|EUEX|RSFS|WASY|"
    r"STMARY|LASY|TXMI|TXSY|TXEX|PXMI|PXSY|PXEX|ESINT|MNSYMBOL|ZXLR|"
    r"[A-Z0-9-]*Math[A-Z0-9-]*|Symbol|LMMathItalic|LMMathSymbols|LMMathExtension)",
    re.IGNORECASE,
)


def is_math_font(font: str) -> bool:
    """True for a math font (by base name, subset prefix removed)."""
    return MATH_FONT_RE.match(font_base_name(font)) is not None


@dataclass(frozen=True, slots=True)
class LineConfig:
    """Line-building tolerances (lengths in centipoints, ratios in percent)."""

    line_tolerance: int = 200
    sup_size_pct: int = 85
    sup_rise: int = 100
    join_gap_pct: int = 12
    sub_drop: int = 300
    overlap_pct: int = 60


LINE_DEFAULTS: Final[LineConfig] = LineConfig()


@dataclass(frozen=True, slots=True)
class Line:
    """One text line of a layout region, in the text frame of its page.

    ``column`` is ``-1`` for a line that spans the column gutter, otherwise the 0-based
    column (``0`` on single-column regions). ``band`` is the layout band the line belongs
    to. ``order`` is the line's position in the document reading order (set by
    :mod:`citeproof.extract.pdf.layout`). ``words`` are in left-to-right order and
    ``word_spans`` give each word's ``[start, end)`` code-point span in ``text``.
    ``superscripts`` are the texts written as ``^{...}``.
    """

    page: int
    column: int
    band: int
    x0: int
    top: int
    x1: int
    bottom: int
    baseline: int
    size: int
    font: str
    text: str
    words: tuple[Word, ...]
    word_spans: tuple[tuple[int, int], ...]
    region: Rect
    superscripts: tuple[str, ...] = ()
    math: bool = False
    reasons: tuple[str, ...] = ()
    order: int = -1
    full_width_block: bool = False
    index: int = field(default=0)

    @property
    def rect(self) -> Rect:
        return Rect(self.x0, self.top, self.x1, self.bottom)

    @property
    def font_base(self) -> str:
        return font_base_name(self.font)

    @property
    def style(self) -> tuple[str, int]:
        """Heading-style signature: font base name and size rounded to 0.1 pt."""
        return (self.font_base, (self.size + 5) // 10)

    @property
    def char_count(self) -> int:
        return sum(w.char_count for w in self.words)

    def with_reasons(self, *codes: str) -> Line:
        return replace(self, reasons=checked_reasons((*self.reasons, *codes)))


def line_sort_key(ln: Line) -> tuple[int, int, int, int]:
    """Geometric order inside one region: top, left edge, stream index of the first word."""
    return (ln.top, ln.x0, ln.index, ln.baseline)


def dominant_size(words: Sequence[Word]) -> int:
    """The most common size weighted by glyph count; ties go to the larger size."""
    counts: Counter[int] = Counter()
    for w in words:
        counts[w.size] += w.char_count
    return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]


def _overlaps(top: int, bottom: int, g_top: int, g_bottom: int, pct: int) -> bool:
    """True when ``[top, bottom]`` overlaps ``[g_top, g_bottom]`` by >= ``pct`` % of the shorter one.

    Glyph boxes of different fonts (a CJK font next to Computer Modern) put their bottoms at
    different depths below the shared baseline; a large vertical overlap still means one line.
    """
    shorter = min(bottom - top, g_bottom - g_top)
    if shorter <= 0:
        return False
    return 100 * (min(bottom, g_bottom) - max(top, g_top)) >= pct * shorter


@dataclass(slots=True)
class _Group:
    base: int
    words: list[Word]
    sup: set[int]  # positions (in ``words``) of superscript words


def _assemble(g: _Group, page: int, column: int, band: int, cfg: LineConfig) -> Line:
    order = sorted(range(len(g.words)), key=lambda k: (g.words[k].x0, g.words[k].index, k))
    ws = [g.words[k] for k in order]
    sup_flags = [k in g.sup for k in order]
    styles: Counter[tuple[str, int]] = Counter()
    for w, is_sup in zip(ws, sup_flags, strict=True):
        if not is_sup:
            styles[(w.font, w.size)] += w.char_count
    if not styles:
        for w in ws:
            styles[(w.font, w.size)] += w.char_count
    (font, size) = max(styles.items(), key=lambda kv: (kv[1], kv[0][1], kv[0][0]))[0]
    math_chars = sum(w.char_count for w in ws if is_math_font(w.font))
    total_chars = sum(w.char_count for w in ws)

    text = ""
    spans: list[tuple[int, int]] = []
    sups: list[str] = []
    prev: Word | None = None
    open_sup = False
    for w, is_sup in zip(ws, sup_flags, strict=True):
        glued = prev is not None and 100 * (w.x0 - prev.x1) < cfg.join_gap_pct * max(w.size, 1)
        if is_sup:
            if glued and open_sup:
                # continue the open superscript group: "^{1,2}" from "1" "," "2"
                text = text[:-1]
                start = len(text)
                text += w.text + "}"
                spans.append((start, start + len(w.text)))
                sups[-1] += w.text
            else:
                if text and not glued:
                    text += " "
                text += "^{"
                start = len(text)
                text += w.text + "}"
                spans.append((start, start + len(w.text)))
                sups.append(w.text)
                open_sup = True
        else:
            if text and not glued:
                text += " "
            start = len(text)
            text += w.text
            spans.append((start, start + len(w.text)))
            open_sup = False
        prev = w
    reasons: set[str] = set()
    for w in ws:
        reasons.update(w.reasons)
    return Line(
        page=page,
        column=column,
        band=band,
        x0=min(w.x0 for w in ws),
        top=min(w.top for w in ws),
        x1=max(w.x1 for w in ws),
        bottom=max(w.bottom for w in ws),
        baseline=g.base,
        size=size,
        font=font,
        text=text,
        words=tuple(ws),
        word_spans=tuple(spans),
        region=Rect.union_all(w.region for w in ws),
        superscripts=tuple(sups),
        math=2 * math_chars > total_chars,
        reasons=checked_reasons(reasons),
        index=min(w.index for w in ws),
    )


def build_lines(
    words: Sequence[Word],
    page: int,
    column: int,
    band: int = 0,
    cfg: LineConfig = LINE_DEFAULTS,
) -> list[Line]:
    """Cluster ``words`` into baseline lines with superscripts; sorted by :func:`line_sort_key`."""
    if not words:
        return []
    body = dominant_size(words)
    normal = sorted(
        (w for w in words if 100 * w.size > cfg.sup_size_pct * body),
        key=lambda w: (w.baseline, w.x0, w.index),
    )
    small = sorted(
        (w for w in words if 100 * w.size <= cfg.sup_size_pct * body),
        key=lambda w: (w.baseline, w.x0, w.index),
    )
    groups: list[_Group] = []
    g_top = g_bottom = 0
    for w in normal:
        if groups and (
            abs(w.baseline - groups[-1].base) <= cfg.line_tolerance
            or _overlaps(w.top, w.bottom, g_top, g_bottom, cfg.overlap_pct)
        ):
            groups[-1].words.append(w)
            g_top, g_bottom = min(g_top, w.top), max(g_bottom, w.bottom)
        else:
            groups.append(_Group(w.baseline, [w], set()))
            g_top, g_bottom = w.top, w.bottom
    normal_groups = list(groups)
    tops = [min(x.top for x in g.words) for g in normal_groups]
    small_groups: list[_Group] = []
    for w in small:
        target: _Group | None = None
        for g, top in zip(normal_groups, tops, strict=True):
            if top - 100 <= w.baseline <= g.base + cfg.sub_drop:
                target = g
                break
        if target is None:
            if small_groups and abs(w.baseline - small_groups[-1].base) <= cfg.line_tolerance:
                small_groups[-1].words.append(w)
            else:
                small_groups.append(_Group(w.baseline, [w], set()))
            continue
        target.words.append(w)
        if target.base - w.baseline >= cfg.sup_rise:
            target.sup.add(len(target.words) - 1)
    lines = [_assemble(g, page, column, band, cfg) for g in normal_groups + small_groups]
    lines.sort(key=line_sort_key)
    return lines
