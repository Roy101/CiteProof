"""Synthetic one-column documents for end-to-end extraction tests.

A document is a list of pages; a page is a list of :class:`L` lines. Text written as
``^{...}`` is drawn as a superscript (smaller glyphs on a raised baseline), glued to the
preceding glyph.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from citeproof.extract.pdf.raw import RawLinkAnnotation, RawNamedDestination, RawPage, RawPdf
from citeproof.model.location import BBox
from tests.unit.pdf_layout.helpers import ENGINES, Glyph, raw_page, text_glyphs

BODY = "ABCDEF+SFRM1000"
HEAD = "ABCDEF+SFBX1440"
SMALL = "ABCDEF+SFRM0800"
PITCH = 1400
TOP = 9000
LEFT = 7200
INDENT = 1000

_SUP = re.compile(r"\^\{([^{}]*)\}")


@dataclass(frozen=True)
class L:
    """One line: text, left edge, size, font and an optional explicit baseline."""

    text: str
    x0: int = LEFT
    size: int = 1000
    font: str = BODY
    baseline: int | None = None


def heading(text: str = "References") -> L:
    return L(text, size=1440, font=HEAD)


def line_glyphs(line: L, baseline: int) -> list[Glyph]:
    out: list[Glyph] = []
    x = line.x0
    pos = 0
    for m in _SUP.finditer(line.text):
        part = line.text[pos : m.start()]
        gs = text_glyphs(part, x, baseline, size=line.size, font=line.font)
        out.extend(gs)
        x = gs[-1].x0 + gs[-1].width if gs else x + 300 * len(part)
        sup_size = line.size * 7 // 10
        sgs = text_glyphs(m.group(1), x, baseline - line.size * 35 // 100, size=sup_size, font=line.font)
        out.extend(sgs)
        x = sgs[-1].x0 + sgs[-1].width if sgs else x
        pos = m.end()
        if pos < len(line.text) and line.text[pos] == " ":
            x += 300 * line.size // 1000
            pos += 1
    out.extend(text_glyphs(line.text[pos:], x, baseline, size=line.size, font=line.font))
    return out


def page(lines: Sequence[L], number: int = 1, label: str | None = None) -> RawPage:
    glyphs: list[Glyph] = []
    baseline = TOP
    for ln in lines:
        b = ln.baseline if ln.baseline is not None else baseline
        glyphs.extend(line_glyphs(ln, b))
        baseline = b + PITCH
    return raw_page(glyphs, number=number, label=label)


def document(
    pages: Sequence[Sequence[L]],
    *,
    labels: Sequence[str | None] | None = None,
    links: Sequence[RawLinkAnnotation] = (),
    destinations: Sequence[RawNamedDestination] = (),
) -> RawPdf:
    raw_pages = []
    for i, lines in enumerate(pages, 1):
        p = page(lines, number=i, label=labels[i - 1] if labels else None)
        page_links = tuple(sorted((lk for lk in links if lk.page == i), key=lambda lk: lk.index))
        if page_links:
            p = p.model_copy(update={"links": page_links})
            p = RawPage.model_validate(p.model_dump())
        raw_pages.append(p)
    dests = tuple(sorted(destinations, key=lambda d: (d.name, d.page or -1)))
    return RawPdf(
        sha256="0" * 64,
        size_bytes=1,
        status="ok",
        page_count=len(raw_pages),
        pages=tuple(raw_pages),
        destinations=dests,
        engines=ENGINES,
    )


def baseline_of(index: int) -> int:
    """Baseline of the ``index``-th line (0-based) of a page without explicit baselines."""
    return TOP + PITCH * index


def bbox(x0: int, top: int, x1: int, bottom: int) -> BBox:
    return BBox(x0=x0, top=top, x1=x1, bottom=bottom)
