"""Header/footer removal, band XY-cut, whitespace-gutter column detection, same-gutter band merge;
reading order with explicit uncertainty.

The algorithms are those of docs/research/08 sections 2.2 and 2.3, on integer centipoints:

1. **Gutter detection** (whitespace projection). The x coverage of words narrower than half
   the page is histogrammed at 1 pt resolution and searched in the 30-70 % width window. A
   run crossed by at most 2 % of the words and at least 6 pt wide is a candidate; the
   widest is shrunk to its least-covered sub-run (hanging-indent entry starts sit inside
   the whitespace). Both sides need at least 6 distinct rows and must overlap vertically.
2. **Bands** (horizontal XY-cuts). The page is cut where a full-width strip of at least
   ``band_gap`` (8 pt) holds no word. Each band gets its own gutter; a band without one
   inherits the gutter of the nearest band above that has one, else the page gutter, when
   none of its rows crosses it.
3. **Merge** vertically adjacent bands whose gutters agree: centres within 4 pt, or
   whitespace runs that overlap (the standard fix for XY-cut interleaving when both
   columns have whitespace at the same height).
4. **Order** inside a band: rows that cross the gutter are spanning lines and cut the band
   into segments; each segment is read column 0, then column 1.
5. **Headers and footers** are removed across the document: a line among the two top-most
   or two bottom-most lines of its page, or inside the 7 % margin band, that is a page
   number or whose digit-normalized text repeats on at least ``max(3, 40 %)`` of the pages.
   A bare number is never judged by repetition; it is a page number when it lies inside the
   margin band, when it follows the page sequence (the same offset from the page position on
   at least three pages), or when it is the outermost line of the page and is a roman
   numeral or the document has fewer than three pages.

Reading order is never decided silently when the geometry is ambiguous. The reason
``column_order_uncertain`` is added to the lines concerned, and to the page, when

* a spanning row sits between column rows of one band (a full-width object inside the
  column flow, the R-CNN failure of docs/research/08 section 2.3), or
* in a multi-column document, a full-width block that holds a float caption or table rows
  interrupts the column flow (where the float belongs in the reading order is unknown).
  Such lines are also marked :attr:`~citeproof.extract.pdf.lines.Line.full_width_block`.

Every sort uses a total key that ends in a stable index.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Final

from citeproof.core.refparse.reasons import checked_reasons
from citeproof.extract.pdf.chars import CharPage, FrameTransform, normalize_page
from citeproof.extract.pdf.lines import LINE_DEFAULTS, Line, LineConfig, build_lines
from citeproof.extract.pdf.raw import RawPdf, diagnostic_sort_key
from citeproof.extract.pdf.words import WORD_DEFAULTS, Word, WordConfig, WordPage, build_words
from citeproof.model.fields import Diagnostic

__all__ = [
    "CAPTION_RE",
    "LAYOUT_DEFAULTS",
    "PAGE_NUMBER_RE",
    "Band",
    "DocumentLayout",
    "Gutter",
    "LayoutConfig",
    "PageLayout",
    "analyze_layout",
    "find_gutter",
    "is_table_row",
    "layout_page",
    "remove_headers_footers",
    "xy_bands",
]

#: A float caption: ``Table 1:``, ``Fig. 2.``, ``Figure 3``, ``Algorithm 1`` ...
CAPTION_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:Table|Tab\.|Fig\.?|Figure|Algorithm|Listing|Chart|Scheme|Plate)\s*[0-9IVXivx]+[A-Za-z]?\s*[:.|]",
)
#: A printed page number line: ``7``, ``xii``, ``Page 3``, ``Page 3 of 12``, ``- 4 -``.
PAGE_NUMBER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:[-\u2013\u2014]\s*)?(?:page\s+)?(?:\d{1,4}|[ivxlc]{1,7})(?:\s+of\s+\d{1,4})?(?:\s*[-\u2013\u2014])?",
    re.IGNORECASE,
)
_NUMERIC_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"^[-+\u2212]?\d+(?:[.,]\d+)?%?$")
_DIGITS_RE: Final[re.Pattern[str]] = re.compile(r"\d+")
_SPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class LayoutConfig:
    """Layout thresholds (lengths in centipoints, ratios in percent)."""

    margin_band_pct: int = 7
    edge_lines: int = 2
    repeat_min_pages: int = 3
    repeat_pct: int = 40
    gutter_min_width: int = 600
    gutter_search_lo_pct: int = 30
    gutter_search_hi_pct: int = 70
    gutter_max_cover_pct: int = 2
    gutter_min_words: int = 20
    min_rows: int = 6
    band_gap: int = 800
    merge_tolerance: int = 400
    cross_margin: int = 100
    table_min_numeric: int = 3
    table_numeric_pct: int = 60
    words: WordConfig = WORD_DEFAULTS
    lines: LineConfig = LINE_DEFAULTS


LAYOUT_DEFAULTS: Final[LayoutConfig] = LayoutConfig()


@dataclass(frozen=True, slots=True)
class Gutter:
    """A vertical whitespace strip between two columns, ``[x0, x1)`` in centipoints.

    ``run_x0``/``run_x1`` delimit the whole whitespace run the gutter was shrunk from.
    """

    x0: int
    x1: int
    run_x0: int = 0
    run_x1: int = 0

    def agrees_with(self, other: Gutter, tolerance: int) -> bool:
        """Same column structure: centres within ``tolerance`` or shared whitespace."""
        if abs(self.center2 - other.center2) <= 2 * tolerance:
            return True
        return min(self.run_x1, other.run_x1) > max(self.run_x0, other.run_x0)

    @property
    def center2(self) -> int:
        """Twice the centre line (integral)."""
        return self.x0 + self.x1

    def crossed_by(self, x0: int, x1: int, margin: int) -> bool:
        """True when ``[x0, x1]`` crosses the centre line by more than ``margin`` on both sides."""
        return 2 * x0 < self.center2 - 2 * margin and 2 * x1 > self.center2 + 2 * margin

    def column_of(self, x0: int, x1: int) -> int:
        return 0 if x0 + x1 < self.center2 else 1

    def column_at(self, x: int) -> int:
        return 0 if 2 * x < self.center2 else 1


@dataclass(frozen=True, slots=True)
class Band:
    """A horizontal slice of a page (after merging), with its gutter if it has columns."""

    index: int
    top: int
    bottom: int
    gutter: Gutter | None
    full_width_block: bool = False
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PageLayout:
    """Layout of one page in its text frame."""

    number: int
    label: str | None
    width: int
    height: int
    transform: FrameTransform
    page_gutter: Gutter | None
    bands: tuple[Band, ...]
    lines: tuple[Line, ...]
    removed: tuple[Line, ...] = ()
    non_upright_chars: int = 0
    reasons: tuple[str, ...] = ()

    @property
    def columns(self) -> int:
        """2 when any band of the page has a gutter, else 1 (0 for a page without text)."""
        if not self.lines:
            return 0
        return 2 if any(b.gutter is not None for b in self.bands) else 1

    def band_at(self, top: int) -> Band | None:
        """The band whose vertical extent contains ``top``, else the first band below it."""
        for b in self.bands:
            if b.top <= top <= b.bottom:
                return b
        for b in self.bands:
            if b.top > top:
                return b
        return None


@dataclass(frozen=True, slots=True)
class DocumentLayout:
    """All pages in reading order. ``lines`` hold every kept line with its ``order`` set."""

    pages: tuple[PageLayout, ...]
    lines: tuple[Line, ...]
    multi_column: bool
    document_gutter: Gutter | None
    diagnostics: tuple[Diagnostic, ...] = ()
    reasons: tuple[str, ...] = field(default=())

    def page(self, number: int) -> PageLayout | None:
        for p in self.pages:
            if p.number == number:
                return p
        return None

    def locate(self, page: int, x: int, top: int) -> int | None:
        """Reading position (``Line.order``) of a visible-frame point, e.g. a named destination.

        The point maps to the first line, in reading order, of the same page and column whose
        bottom lies below the point. ``None`` when the page has no such line.
        """
        pl = self.page(page)
        if pl is None:
            return None
        tx, ty = pl.transform.point(x, top)
        for ln in pl.lines:
            if ln.bottom <= ty:
                continue
            band = pl.bands[ln.band] if 0 <= ln.band < len(pl.bands) else None
            if (
                band is not None
                and band.gutter is not None
                and ln.column >= 0
                and band.gutter.column_at(tx) != ln.column
            ):
                continue
            return ln.order
        return None

    def column_at(self, page: int, x: int, top: int) -> int:
        """Column (``-1`` unknown, ``0``/``1``) of a visible-frame point by the band gutter there."""
        pl = self.page(page)
        if pl is None:
            return -1
        tx, ty = pl.transform.point(x, top)
        band = pl.band_at(ty)
        if band is None or band.gutter is None:
            return 0
        return band.gutter.column_at(tx)


# -- gutters and bands ------------------------------------------------------------------------


def _floor_pt(v: int) -> int:
    return v // 100


def find_gutter(words: Sequence[Word], width: int, cfg: LayoutConfig = LAYOUT_DEFAULTS) -> Gutter | None:
    """The column gutter of ``words`` by whitespace projection, or ``None``.

    A bare number alone on its row (a page number, usually centred on the gutter) is not
    projected; otherwise the strip between the entry labels and the text of a numbered right
    column can look emptier than the gutter itself.
    """
    lone_numbers = {
        row[0].index
        for row in _rows(words, cfg.lines.line_tolerance)
        if len(row) == 1 and PAGE_NUMBER_RE.fullmatch(row[0].text.strip()) is not None
    }
    body = [w for w in words if 2 * w.width < width and w.index not in lone_numbers]
    if len(body) < cfg.gutter_min_words or width <= 0:
        return None
    n = _floor_pt(width) + 2
    cover = [0] * n
    for w in body:
        lo = max(0, _floor_pt(w.x0))
        hi = min(n - 1, _floor_pt(w.x1))
        for x in range(lo, hi + 1):
            cover[x] += 1
    limit = max(1, cfg.gutter_max_cover_pct * len(body) // 100)
    lo_x = width * cfg.gutter_search_lo_pct // 10000
    hi_x = min(n - 1, width * cfg.gutter_search_hi_pct // 10000)
    min_w = cfg.gutter_min_width // 100
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for x in range(lo_x, hi_x + 1):
        empty = cover[x] <= limit
        if empty and start is None:
            start = x
        if (not empty or x == hi_x) and start is not None:
            end = x if not empty else x + 1
            if end - start >= min_w:
                runs.append((start, end))
            start = None
    if not runs:
        return None
    best = max(runs, key=lambda r: (r[1] - r[0], -r[0]))
    least = min(cover[best[0] : best[1]])
    subs: list[tuple[int, int]] = []
    st: int | None = None
    for x in range(best[0], best[1] + 1):
        ok = x < best[1] and cover[x] == least
        if ok and st is None:
            st = x
        if not ok and st is not None:
            subs.append((st, x))
            st = None
    sub = max(subs, key=lambda r: (r[1] - r[0], -r[0]))
    g = Gutter(sub[0] * 100, sub[1] * 100, best[0] * 100, best[1] * 100)
    left = [w for w in body if 2 * w.x1 <= g.center2]
    right = [w for w in body if 2 * w.x0 >= g.center2]
    if (
        len({_floor_pt(w.bottom) for w in left}) < cfg.min_rows
        or len({_floor_pt(w.bottom) for w in right}) < cfg.min_rows
    ):
        return None
    lo_y = max(min(w.top for w in left), min(w.top for w in right))
    hi_y = min(max(w.bottom for w in left), max(w.bottom for w in right))
    if hi_y - lo_y <= 3 * cfg.min_rows * 100:
        return None
    return g


def xy_bands(words: Sequence[Word], cfg: LayoutConfig = LAYOUT_DEFAULTS) -> list[list[Word]]:
    """Horizontal XY-cuts: split where no word occupies a full-width strip >= ``band_gap``."""
    bands: list[list[Word]] = []
    bottom = 0
    for w in sorted(words, key=lambda w: (w.top, w.x0, w.index)):
        if bands and w.top - bottom >= cfg.band_gap:
            bands.append([w])
            bottom = w.bottom
            continue
        if not bands:
            bands.append([w])
            bottom = w.bottom
            continue
        bands[-1].append(w)
        bottom = max(bottom, w.bottom)
    return bands


def _rows(words: Sequence[Word], tol: int) -> list[list[Word]]:
    """Baseline rows of ``words`` (chained within ``tol``), in top-to-bottom order."""
    rows: list[list[Word]] = []
    base = 0
    for w in sorted(words, key=lambda w: (w.baseline, w.x0, w.index)):
        if rows and abs(w.baseline - base) <= tol:
            rows[-1].append(w)
        else:
            rows.append([w])
            base = w.baseline
    return rows


def _row_crosses(row: Sequence[Word], gutter: Gutter, cfg: LayoutConfig) -> bool:
    """True when a row of words runs across ``gutter``.

    A word may cross the centre line, or the row may leave less whitespace there than the
    narrowest gutter (``gutter_min_width``): a caption or a full-width sentence whose word
    gaps happen to fall on the centre line still spans.
    """
    left: int | None = None
    right: int | None = None
    for w in row:
        if gutter.crossed_by(w.x0, w.x1, cfg.cross_margin):
            return True
        if w.x0 + w.x1 < gutter.center2:
            left = w.x1 if left is None else max(left, w.x1)
        else:
            right = w.x0 if right is None else min(right, w.x0)
    return left is not None and right is not None and right - left < cfg.gutter_min_width


def _order_band(
    words: Sequence[Word], gutter: Gutter | None, page: int, band: int, cfg: LayoutConfig
) -> tuple[list[Line], bool]:
    """Lines of one band in reading order, and whether that order is uncertain."""
    if gutter is None:
        return build_lines(words, page, 0, band, cfg.lines), False
    spanning: list[Word] = []
    cols: tuple[list[Word], list[Word]] = ([], [])
    for row in _rows(words, cfg.lines.line_tolerance):
        if _row_crosses(row, gutter, cfg):
            spanning.extend(row)
        else:
            for w in row:
                cols[gutter.column_of(w.x0, w.x1)].append(w)
    span_lines = build_lines(spanning, page, -1, band, cfg.lines)
    col_lines = [build_lines(cols[c], page, c, band, cfg.lines) for c in (0, 1)]
    col_all = col_lines[0] + col_lines[1]
    uncertain = any(
        any(c.bottom <= s.top for c in col_all) and any(c.top >= s.bottom for c in col_all)
        for s in span_lines
    )
    ordered: list[Line] = []
    cuts = sorted({s.top for s in span_lines})
    prev: int | None = None
    for cut in [*cuts, None]:
        for c in (0, 1):
            ordered.extend(
                ln
                for ln in col_lines[c]
                if (prev is None or ln.top >= prev) and (cut is None or ln.top < cut)
            )
        if cut is not None:
            ordered.extend(s for s in span_lines if s.top == cut)
        prev = cut
    return ordered, uncertain


def layout_page(
    number: int,
    label: str | None,
    width: int,
    height: int,
    transform: FrameTransform,
    words: Sequence[Word],
    cfg: LayoutConfig = LAYOUT_DEFAULTS,
    non_upright_chars: int = 0,
    document_gutter: Gutter | None = None,
) -> PageLayout:
    """Bands, gutters and ordered lines of one page (headers and footers still included).

    ``document_gutter`` is the gutter of a two-column document; a band that finds no gutter
    of its own, above it or on its page falls back to it (see :func:`analyze_layout`).
    """
    page_gutter = find_gutter(words, width, cfg)
    raw_bands: list[tuple[list[Word], Gutter | None]] = []
    above: Gutter | None = None
    for b in xy_bands(words, cfg):
        g = find_gutter(b, width, cfg)
        if g is None:
            # A band too short for a gutter of its own takes the gutter of the band above
            # it, else the page's, else the document's, when no row of the band crosses it.
            # The page's gutter can sit in the strip between the labels and the text of a
            # numbered right column; the document's serves a page whose right column holds
            # only a few lines (the last lines of a reference list), but not a table, whose
            # cells may leave the gutter free.
            rows = _rows(b, cfg.lines.line_tolerance)
            tabular = any(is_table_row(" ".join(w.text for w in row), cfg) for row in rows)
            for cand in (above, page_gutter, None if tabular else document_gutter):
                if cand is not None and not any(_row_crosses(row, cand, cfg) for row in rows):
                    g = cand
                    break
        if g is not None:
            above = g
        raw_bands.append((b, g))
    merged: list[tuple[list[Word], Gutter | None]] = []
    for b, g in raw_bands:
        if merged:
            mb, mg = merged[-1]
            if mg is not None and g is not None and mg.agrees_with(g, cfg.merge_tolerance):
                merged[-1] = (mb + b, mg)
                continue
        merged.append((b, g))
    bands: list[Band] = []
    lines: list[Line] = []
    page_reasons: set[str] = set()
    for i, (b, g) in enumerate(merged):
        ordered, uncertain = _order_band(b, g, number, i, cfg)
        reasons: tuple[str, ...] = ()
        if uncertain:
            reasons = ("column_order_uncertain",)
            page_reasons.add("column_order_uncertain")
            ordered = [ln.with_reasons(*reasons) for ln in ordered]
        bands.append(
            Band(
                index=i,
                top=min(w.top for w in b),
                bottom=max(w.bottom for w in b),
                gutter=g,
                reasons=reasons,
            )
        )
        lines.extend(ordered)
    return PageLayout(
        number=number,
        label=label,
        width=width,
        height=height,
        transform=transform,
        page_gutter=page_gutter,
        bands=tuple(bands),
        lines=tuple(lines),
        non_upright_chars=non_upright_chars,
        reasons=checked_reasons(page_reasons),
    )


# -- headers and footers ------------------------------------------------------------------------


def _repeat_key(text: str) -> str:
    return _DIGITS_RE.sub("#", _SPACE_RE.sub(" ", text.strip().lower()))


def _edge_positions(page: PageLayout, cfg: LayoutConfig) -> tuple[set[int], set[int]]:
    """Positions (into ``page.lines``) of edge lines, and of the outermost line at each edge."""
    by_top = sorted(range(len(page.lines)), key=lambda k: (page.lines[k].top, page.lines[k].x0, k))
    k = cfg.edge_lines
    edge = set(by_top[:k]) | set(by_top[-k:])
    band = page.height * cfg.margin_band_pct // 100
    for i, ln in enumerate(page.lines):
        if ln.top < band or ln.bottom > page.height - band:
            edge.add(i)
    by_bottom = sorted(range(len(page.lines)), key=lambda k: (-page.lines[k].bottom, page.lines[k].x0, k))
    outer = set(by_top[:1]) | set(by_bottom[:1])
    return edge, outer


def _page_offset(text: str, page: int) -> int | None:
    """``N - page`` for a line printed as an arabic page number ``N``; ``None`` otherwise."""
    t = text.strip()
    if PAGE_NUMBER_RE.fullmatch(t) is None:
        return None
    m = _DIGITS_RE.search(t)
    return None if m is None else int(m.group(0)) - page


def remove_headers_footers(
    pages: Sequence[PageLayout], cfg: LayoutConfig = LAYOUT_DEFAULTS
) -> tuple[PageLayout, ...]:
    """Drop running headers, footers and page numbers (see the module docstring)."""
    edges = [_edge_positions(p, cfg) for p in pages]
    repeats: Counter[str] = Counter()
    for p, (edge, _) in zip(pages, edges, strict=True):
        repeats.update({_repeat_key(p.lines[i].text) for i in edge})
    text_pages = sum(1 for p in pages if p.lines)
    need = max(cfg.repeat_min_pages, cfg.repeat_pct * text_pages // 100)
    band_of = cfg.margin_band_pct
    # A number printed as a page number differs from the page's position by the same offset
    # on every page that carries one.
    offsets: Counter[int] = Counter()
    for p, (edge, _) in zip(pages, edges, strict=True):
        offsets.update({off for i in edge if (off := _page_offset(p.lines[i].text, p.number)) is not None})
    out: list[PageLayout] = []
    for p, (edge, outer) in zip(pages, edges, strict=True):
        keep: list[Line] = []
        removed: list[Line] = []
        margin = p.height * band_of // 100
        for i, ln in enumerate(p.lines):
            if i in edge:
                in_margin = ln.top < margin or ln.bottom > p.height - margin
                if PAGE_NUMBER_RE.fullmatch(ln.text.strip()) is not None:
                    # A bare number is judged as a page number only (as a repeated line every
                    # number would match every other). Outside the margin band it must follow
                    # the page sequence of other pages, or be the outermost line and either
                    # roman, in step with one other page, or in a short document: "2045", the
                    # end of a DOI at the foot of a reference column, is not a page number.
                    off = _page_offset(ln.text, p.number)
                    in_sequence = off is not None and offsets[off] >= cfg.repeat_min_pages
                    outermost = i in outer and (
                        off is None or offsets[off] >= 2 or text_pages < cfg.repeat_min_pages
                    )
                    drop = in_margin or in_sequence or outermost
                else:
                    drop = repeats[_repeat_key(ln.text)] >= need
                if drop:
                    removed.append(ln)
                    continue
            keep.append(ln)
        out.append(replace(p, lines=tuple(keep), removed=tuple(removed)))
    return tuple(out)


# -- floats in multi-column documents -------------------------------------------------------------


def is_table_row(text: str, cfg: LayoutConfig = LAYOUT_DEFAULTS) -> bool:
    """True for a line that looks like a table row: mostly numeric cells."""
    tokens = text.split()
    numeric = sum(1 for t in tokens if _NUMERIC_TOKEN_RE.match(t))
    return numeric >= cfg.table_min_numeric and 100 * numeric >= cfg.table_numeric_pct * len(tokens)


def _document_gutter(pages: Sequence[PageLayout], cfg: LayoutConfig) -> tuple[bool, Gutter | None]:
    gutters = [p.page_gutter for p in pages if p.page_gutter is not None and p.lines]
    text_pages = sum(1 for p in pages if p.lines)
    if not gutters:
        return False, None
    # the most common gutter (within the merge tolerance); ties go to the leftmost
    best: Gutter | None = None
    best_n = -1
    for g in sorted(gutters, key=lambda g: (g.x0, g.x1)):
        n = sum(1 for h in gutters if abs(h.center2 - g.center2) <= 2 * cfg.merge_tolerance)
        if n > best_n:
            best, best_n = g, n
    return 2 * len(gutters) >= text_pages, best


def _mark_floats(pages: Sequence[PageLayout], gutter: Gutter, cfg: LayoutConfig) -> tuple[PageLayout, ...]:
    out: list[PageLayout] = []
    first_text_page = next((p.number for p in pages if p.lines), None)
    for p in pages:
        lines_by_band: dict[int, list[Line]] = {}
        for ln in p.lines:
            lines_by_band.setdefault(ln.band, []).append(ln)
        full = []
        for b in p.bands:
            bl = lines_by_band.get(b.index, [])
            crosses = any(gutter.crossed_by(ln.x0, ln.x1, cfg.cross_margin) for ln in bl)
            full.append(b.gutter is None and bool(bl) and crosses)
        float_bands: set[int] = set()
        seen_columns = False
        i = 0
        while i < len(p.bands):
            b = p.bands[i]
            if not full[i]:
                if b.gutter is not None and lines_by_band.get(b.index):
                    seen_columns = True
                i += 1
                continue
            j = i
            while j < len(p.bands) and full[j]:
                j += 1
            run = [ln for k in range(i, j) for ln in lines_by_band.get(p.bands[k].index, [])]
            floatish = any(CAPTION_RE.match(ln.text) or is_table_row(ln.text, cfg) for ln in run)
            title_block = p.number == first_text_page and not seen_columns
            if floatish and not title_block:
                float_bands.update(p.bands[k].index for k in range(i, j))
            i = j
        if not float_bands:
            out.append(p)
            continue
        reason = "column_order_uncertain"
        new_lines = tuple(
            replace(ln.with_reasons(reason), full_width_block=True) if ln.band in float_bands else ln
            for ln in p.lines
        )
        new_bands = tuple(
            replace(b, full_width_block=True, reasons=checked_reasons((*b.reasons, reason)))
            if b.index in float_bands
            else b
            for b in p.bands
        )
        out.append(
            replace(p, lines=new_lines, bands=new_bands, reasons=checked_reasons((*p.reasons, reason)))
        )
    return tuple(out)


# -- document -------------------------------------------------------------------------------------


def _layout_words(
    cp: CharPage, wp: WordPage, cfg: LayoutConfig, document_gutter: Gutter | None
) -> PageLayout:
    return layout_page(
        wp.number,
        wp.label,
        wp.width,
        wp.height,
        cp.transform,
        wp.words,
        cfg,
        non_upright_chars=wp.non_upright_chars,
        document_gutter=document_gutter,
    )


def analyze_layout(raw: RawPdf, cfg: LayoutConfig = LAYOUT_DEFAULTS) -> DocumentLayout:
    """Normalize, build words and lay out every read page; returns the document reading order."""
    pages: list[PageLayout] = []
    diags: list[Diagnostic] = []
    built: list[tuple[CharPage, WordPage]] = []
    for rp in raw.pages:
        cp = normalize_page(rp)
        diags.extend(cp.diagnostics)
        wp = build_words(cp, cfg.words)
        built.append((cp, wp))
        pages.append(_layout_words(cp, wp, cfg, None))
    cleaned = remove_headers_footers(pages, cfg)
    multi, gutter = _document_gutter(cleaned, cfg)
    if multi and gutter is not None:
        # a short band without a gutter of its own (two lines at the top of the right column
        # on the last page of a reference list) is read with the document's gutter when no
        # row of it crosses that gutter; otherwise its two columns would be read as one
        relaid = [
            _layout_words(cp, wp, cfg, gutter) if any(b.gutter is None for b in p.bands) else p
            for (cp, wp), p in zip(built, pages, strict=True)
        ]
        if relaid != pages:
            cleaned = remove_headers_footers(relaid, cfg)
        cleaned = _mark_floats(cleaned, gutter, cfg)
    ordered: list[PageLayout] = []
    all_lines: list[Line] = []
    for p in cleaned:
        renumbered: list[Line] = []
        for ln in p.lines:
            renumbered.append(replace(ln, order=len(all_lines) + len(renumbered)))
        all_lines.extend(renumbered)
        ordered.append(replace(p, lines=tuple(renumbered)))
    doc_reasons: set[str] = set()
    for p in ordered:
        doc_reasons.update(p.reasons)
    return DocumentLayout(
        pages=tuple(ordered),
        lines=tuple(all_lines),
        multi_column=multi,
        document_gutter=gutter,
        diagnostics=tuple(sorted(diags, key=diagnostic_sort_key)),
        reasons=checked_reasons(doc_reasons),
    )
