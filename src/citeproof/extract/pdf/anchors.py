"""Hyperref cite.* destination/link handling as runtime signal (entry starts, citation->reference
links) and as test oracle.

hyperref writes one named destination ``cite.<key>`` (biblatex: ``cite.<refsection>@<key>``)
per bibliography item and one ``/Link`` annotation per printed citation label. Both are
author-generated, deterministic data, not inference (docs/research/08 section 4):

* :func:`locate_anchors` maps every ``cite.*`` destination to the reference line it marks.
  hyperref raises the anchor by about one ``\\baselineskip`` above the item's first baseline,
  at the left edge of the label box. The marked line is therefore the first line of the
  reference section, on the destination's page, whose top lies at or below the anchor
  (``anchor_tolerance``, 1 pt) and whose horizontal extent, widened to the left by
  ``anchor_reach`` (40 pt, the label width), contains the anchor's x position. Two
  destinations that land on one line, or a destination that lands on no line, invalidate
  the anchors as a splitting signal (the caller reports ``pdf.anchor_mismatch``).
* :func:`cite_links` collects the citation link annotations on the pages outside the
  reference list and merges the pieces of one printed citation: natbib's ``\\citet`` gives two
  annotations (name and year), and a citation broken across lines gives one per line.
  Consecutive annotations to the same destination are merged when they sit on the same
  line within ``merge_gap`` (40 pt) of each other, or when the first ends at the right edge
  of its line and the next starts at the left edge of the following line. Repeated
  citations of one reference elsewhere on the page stay separate.

Geometry is compared in the layout's text frame (the page rotation undone).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from citeproof.extract.pdf.chars import Rect
from citeproof.extract.pdf.layout import DocumentLayout
from citeproof.extract.pdf.lines import Line
from citeproof.extract.pdf.raw import RawLinkAnnotation, RawPdf

__all__ = [
    "ANCHOR_DEFAULTS",
    "AnchorConfig",
    "AnchorTarget",
    "CiteLink",
    "anchor_key",
    "cite_links",
    "locate_anchors",
]

_REFSECTION_RE: Final = re.compile(r"^[0-9]+@")


@dataclass(frozen=True, slots=True)
class AnchorConfig:
    """Anchor tolerances in centipoints."""

    anchor_tolerance: int = 100
    anchor_reach: int = 4000
    merge_gap: int = 4000
    edge_tolerance: int = 300


ANCHOR_DEFAULTS: Final[AnchorConfig] = AnchorConfig()


def anchor_key(dest_name: str) -> str:
    """The citation key of a ``cite.*`` destination (``cite.0@key`` -> ``key``)."""
    name = dest_name[5:] if dest_name.startswith("cite.") else dest_name
    return _REFSECTION_RE.sub("", name, count=1)


@dataclass(frozen=True, slots=True)
class AnchorTarget:
    """A ``cite.*`` destination and the reference line it marks (``line_order`` ``None``: none)."""

    name: str
    key: str
    page: int | None
    x: int | None
    top: int | None
    line_order: int | None


@dataclass(frozen=True, slots=True)
class CiteLink:
    """One printed citation as linked by hyperref: the merged annotation pieces.

    ``rects`` are the pieces in the visible page frame; ``line_orders`` the reading positions
    of the lines they sit on (``-1`` when a piece overlaps no line).
    """

    page: int
    dest_name: str
    key: str
    rects: tuple[Rect, ...]
    line_orders: tuple[int, ...]
    annotation_indexes: tuple[int, ...]

    @property
    def sort_key(self) -> tuple[int, int, int, int]:
        first = min((o for o in self.line_orders if o >= 0), default=1 << 30)
        return (first, self.page, self.rects[0].x0, self.annotation_indexes[0])


def locate_anchors(
    raw: RawPdf,
    layout: DocumentLayout,
    lines: Sequence[Line],
    cfg: AnchorConfig = ANCHOR_DEFAULTS,
) -> tuple[AnchorTarget, ...]:
    """Map every ``cite.*`` destination to a line of ``lines`` (the reference lines).

    Sorted by (line order, name); unplaced destinations come last, by name.
    """
    by_page: dict[int, list[Line]] = {}
    for ln in lines:
        by_page.setdefault(ln.page, []).append(ln)
    out: list[AnchorTarget] = []
    for d in raw.cite_destinations:
        order: int | None = None
        pl = layout.page(d.page) if d.page is not None else None
        if pl is not None and d.x is not None and d.top is not None:
            tx, ty = pl.transform.point(d.x, d.top)
            best: Line | None = None
            for ln in by_page.get(pl.number, ()):
                if ln.top < ty - cfg.anchor_tolerance:
                    continue
                if not (ln.x0 - cfg.anchor_reach <= tx <= ln.x1):
                    continue
                if best is None or (ln.top, ln.order) < (best.top, best.order):
                    best = ln
            if best is not None:
                order = best.order
        out.append(AnchorTarget(d.name, anchor_key(d.name), d.page, d.x, d.top, order))
    out.sort(key=lambda a: (a.line_order if a.line_order is not None else 1 << 30, a.name))
    return tuple(out)


def _overlap_line(rect: Rect, lines: Sequence[Line]) -> Line | None:
    """The line whose vertical span holds the rectangle's vertical centre and overlaps it."""
    cy2 = rect.top + rect.bottom
    best: Line | None = None
    for ln in lines:
        hit = 2 * ln.top <= cy2 <= 2 * ln.bottom and ln.x0 <= rect.x1 and rect.x0 <= ln.x1
        if hit and (best is None or ln.order < best.order):
            best = ln
    if best is not None:
        return best
    for ln in lines:  # thin annotations: any vertical overlap
        hit = ln.top < rect.bottom and rect.top < ln.bottom and ln.x0 <= rect.x1 and rect.x0 <= ln.x1
        if hit and (best is None or ln.order < best.order):
            best = ln
    return best


def cite_links(
    raw: RawPdf,
    layout: DocumentLayout,
    exclude_orders: tuple[int, int] | None = None,
    cfg: AnchorConfig = ANCHOR_DEFAULTS,
) -> tuple[CiteLink, ...]:
    """Merged citation links of the document, in reading order.

    ``exclude_orders`` is a ``[start, end)`` range of line orders (the reference section);
    links on those lines (back-references inside the list) are not citations.
    """
    out: list[CiteLink] = []
    for page in raw.pages:
        pl = layout.page(page.number)
        if pl is None:
            continue
        cites = [ln for ln in page.links if ln.is_cite and ln.dest_name is not None]
        pending: list[tuple[RawLinkAnnotation, Rect, Line | None]] = []
        for a in cites:
            text_rect = pl.transform.rect(Rect(a.bbox.x0, a.bbox.top, a.bbox.x1, a.bbox.bottom))
            line = _overlap_line(text_rect, pl.lines)
            if (
                line is not None
                and exclude_orders is not None
                and exclude_orders[0] <= line.order < exclude_orders[1]
            ):
                continue
            pending.append((a, text_rect, line))
        groups: list[list[tuple[RawLinkAnnotation, Rect, Line | None]]] = []
        for item in pending:
            if groups and _continues(groups[-1][-1], item, cfg):
                groups[-1].append(item)
            else:
                groups.append([item])
        for g in groups:
            name = g[0][0].dest_name
            assert name is not None
            out.append(
                CiteLink(
                    page=page.number,
                    dest_name=name,
                    key=anchor_key(name),
                    rects=tuple(Rect(a.bbox.x0, a.bbox.top, a.bbox.x1, a.bbox.bottom) for a, _, _ in g),
                    line_orders=tuple(ln.order if ln is not None else -1 for _, _, ln in g),
                    annotation_indexes=tuple(a.index for a, _, _ in g),
                )
            )
    out.sort(key=lambda c: c.sort_key)
    return tuple(out)


def _continues(
    prev: tuple[RawLinkAnnotation, Rect, Line | None],
    cur: tuple[RawLinkAnnotation, Rect, Line | None],
    cfg: AnchorConfig,
) -> bool:
    a, ra, la = prev
    b, rb, lb = cur
    if a.dest_name != b.dest_name or la is None or lb is None:
        return False
    if la.order == lb.order:
        if _rect_text(la, ra).endswith("]") and _rect_text(lb, rb).startswith("["):
            return False  # two bracket groups ("[WPN+19] [WPN+19]"): two citations
        return 0 <= rb.x0 - ra.x1 <= cfg.merge_gap
    if lb.order == la.order + 1:
        return ra.x1 >= la.x1 - cfg.edge_tolerance and rb.x0 <= lb.x0 + cfg.edge_tolerance
    return False


def _rect_text(line: Line, rect: Rect) -> str:
    """The text of the line's words whose vertical centre lies in ``rect`` and that overlap it."""
    parts = [
        w.text
        for w in line.words
        if w.region.x0 < rect.x1
        and rect.x0 < w.region.x1
        and rect.top <= (w.region.top + w.region.bottom) // 2 <= rect.bottom
    ]
    return " ".join(parts).strip()
