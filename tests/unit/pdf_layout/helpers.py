"""Builders for synthetic pages: glyphs laid out on a grid of centipoints."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from citeproof.extract.pdf.chars import Char, Rect
from citeproof.extract.pdf.raw import PdfStatus, RawChar, RawPage, RawPdf, RawPdfEngines
from citeproof.extract.pdf.words import Word
from citeproof.model.location import BBox

FONT = "ABCDEF+SFRM1000"
SIZE = 1000  # 10 pt
ADVANCE = 500  # 5 pt per glyph
SPACE = 300  # 3 pt between words
PAGE_W = 61200
PAGE_H = 79200

ENGINES = RawPdfEngines(pdfplumber="0", pdfminer="0", pypdfium2="0", pdfium="0")


@dataclass(frozen=True, slots=True)
class Glyph:
    text: str
    x0: int
    baseline: int
    size: int = SIZE
    font: str = FONT
    width: int = ADVANCE
    upright: bool = True

    def raw(self, index: int) -> RawChar:
        return RawChar(
            index=index,
            text=self.text,
            font=self.font,
            size=self.size,
            x0=self.x0,
            top=self.baseline - self.size,
            x1=self.x0 + self.width,
            bottom=self.baseline,
            upright=self.upright,
        )


def text_glyphs(
    text: str,
    x0: int,
    baseline: int,
    *,
    size: int = SIZE,
    font: str = FONT,
    advance: int | None = None,
    space: int | None = None,
) -> list[Glyph]:
    """Glyphs for ``text``; spaces advance by ``space`` and emit no glyph."""
    adv = advance if advance is not None else ADVANCE * size // SIZE
    gap = space if space is not None else SPACE * size // SIZE
    out: list[Glyph] = []
    x = x0
    for ch in text:
        if ch == " ":
            x += gap
            continue
        out.append(Glyph(ch, x, baseline, size=size, font=font, width=adv))
        x += adv
    return out


def raw_page(
    glyphs: Iterable[Glyph],
    *,
    number: int = 1,
    width: int = PAGE_W,
    height: int = PAGE_H,
    rotation: int = 0,
    label: str | None = None,
) -> RawPage:
    chars = tuple(g.raw(i) for i, g in enumerate(glyphs))
    return RawPage(
        number=number,
        label=label,
        width=width,
        height=height,
        rotation=rotation,
        mediabox=BBox(x0=0, top=0, x1=width, bottom=height),
        chars=chars,
    )


def raw_pdf(pages: Sequence[RawPage]) -> RawPdf:
    return RawPdf(
        sha256="0" * 64,
        size_bytes=1,
        status=PdfStatus.OK,
        page_count=len(pages),
        pages=tuple(pages),
        engines=ENGINES,
    )


def word(
    text: str,
    x0: int,
    baseline: int,
    *,
    size: int = SIZE,
    font: str = FONT,
    index: int = 0,
    page: int = 1,
) -> Word:
    """A word with one glyph per character at the default advance."""
    x1 = x0 + len(text) * ADVANCE * size // SIZE
    top = baseline - size
    return Word(
        page=page,
        index=index,
        text=text,
        font=font,
        size=size,
        x0=x0,
        top=top,
        x1=x1,
        bottom=baseline,
        baseline=baseline,
        region=Rect(x0, top, x1, baseline),
        char_count=len(text),
    )


def char(text: str, x0: int, baseline: int, *, index: int = 0, size: int = SIZE, font: str = FONT) -> Char:
    top = baseline - size
    return Char(
        page=1,
        index=index,
        text=text,
        font=font,
        size=size,
        x0=x0,
        top=top,
        x1=x0 + ADVANCE,
        bottom=baseline,
        upright=True,
        region=Rect(x0, top, x0 + ADVANCE, baseline),
    )
