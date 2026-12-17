"""WordBuilder with size-relative x tolerance and font-change rejoin; total sort keys only.

Words are built from the normalized glyphs of :mod:`citeproof.extract.pdf.chars`:

1. Glyphs that are not upright in the text frame (an arXiv side stamp, a turned table) are
   set aside and counted; whitespace glyphs only separate words.
2. Glyphs are grouped into rows by chaining their ``top`` within ``y_tolerance`` (the
   pdfplumber default, 3 pt), in the total order ``(top, x0, index)``.
3. Inside a row, glyphs are taken in ``(x0, index)`` order and a new word starts when the
   horizontal gap exceeds ``x_tolerance_ratio`` x the font size (0.15, research note 08
   section 2.1), when the glyph steps back left by more than that tolerance, or when the
   font or size changes.

Words split only by a font or size change (``Proceedings`` in italics followed by a roman
comma, or a superscript glued to a word) are joined back into one token by the line builder
(:mod:`citeproof.extract.pdf.lines`), which knows the baseline context.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from citeproof.core.refparse.reasons import checked_reasons
from citeproof.extract.pdf.chars import Char, CharPage, Rect

__all__ = ["WORD_DEFAULTS", "Word", "WordConfig", "WordPage", "build_words", "word_sort_key"]


@dataclass(frozen=True, slots=True)
class WordConfig:
    """Word-building tolerances. Ratios are in percent of the font size; lengths in centipoints."""

    x_tolerance_pct: int = 15
    y_tolerance: int = 300


WORD_DEFAULTS: Final[WordConfig] = WordConfig()


@dataclass(frozen=True, slots=True)
class Word:
    """A run of glyphs with one font and size and no gap wider than the tolerance.

    Geometry is in the text frame; ``region`` is the box in the visible page frame.
    ``index`` is the smallest content-stream index of its glyphs (a stable tie-breaker).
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
    baseline: int
    region: Rect
    char_count: int
    reasons: tuple[str, ...] = ()

    @property
    def rect(self) -> Rect:
        return Rect(self.x0, self.top, self.x1, self.bottom)

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def center_x2(self) -> int:
        """Twice the horizontal centre (kept integral)."""
        return self.x0 + self.x1


@dataclass(frozen=True, slots=True)
class WordPage:
    """The words of one page plus the page's text-frame geometry."""

    number: int
    label: str | None
    width: int
    height: int
    words: tuple[Word, ...]
    non_upright_chars: int = 0


def word_sort_key(w: Word) -> tuple[int, int, int]:
    """Total reading key of a word: top, left edge, stream index."""
    return (w.top, w.x0, w.index)


def _rows(chars: Sequence[Char], y_tol: int) -> list[list[Char]]:
    ordered = sorted(chars, key=lambda c: (c.top, c.x0, c.index))
    rows: list[list[Char]] = []
    last_top: int | None = None
    for c in ordered:
        if rows and last_top is not None and c.top - last_top <= y_tol:
            rows[-1].append(c)
        else:
            rows.append([c])
        last_top = c.top
    return rows


def _make_word(run: Sequence[Char]) -> Word:
    region = Rect.union_all(c.region for c in run)
    reasons: set[str] = set()
    for c in run:
        reasons.update(c.reasons)
    # The baseline is the most common glyph bottom (the first one on ties): a lowered glyph
    # such as the E of the TeX logo does not move the word off its line.
    counts: dict[int, int] = {}
    for c in run:
        counts[c.bottom] = counts.get(c.bottom, 0) + 1
    first: dict[int, int] = {}
    for k, c in enumerate(run):
        first.setdefault(c.bottom, k)
    baseline = max(counts, key=lambda b: (counts[b], -first[b]))
    return Word(
        page=run[0].page,
        index=min(c.index for c in run),
        text="".join(c.text for c in run),
        font=run[0].font,
        size=run[0].size,
        x0=min(c.x0 for c in run),
        top=min(c.top for c in run),
        x1=max(c.x1 for c in run),
        bottom=max(c.bottom for c in run),
        baseline=baseline,
        region=region,
        char_count=len(run),
        reasons=checked_reasons(reasons),
    )


def _split_row(row: Sequence[Char], cfg: WordConfig) -> list[Word]:
    words: list[Word] = []
    run: list[Char] = []
    for c in sorted(row, key=lambda c: (c.x0, c.index)):
        if c.is_space:
            if run:
                words.append(_make_word(run))
                run = []
            continue
        if run:
            prev = run[-1]
            tol = cfg.x_tolerance_pct * max(prev.size, 1)
            gap = c.x0 - prev.x1
            if 100 * gap > tol or 100 * (prev.x0 - c.x0) > tol or c.font != prev.font or c.size != prev.size:
                words.append(_make_word(run))
                run = []
        run.append(c)
    if run:
        words.append(_make_word(run))
    return words


def build_words(page: CharPage, cfg: WordConfig = WORD_DEFAULTS) -> WordPage:
    """Build the words of one normalized page, sorted by :func:`word_sort_key`."""
    upright = [c for c in page.chars if c.upright]
    non_upright = sum(1 for c in page.chars if not c.upright and not c.is_space)
    words: list[Word] = []
    for row in _rows(upright, cfg.y_tolerance):
        words.extend(_split_row(row, cfg))
    words.sort(key=word_sort_key)
    return WordPage(
        number=page.number,
        label=page.label,
        width=page.width,
        height=page.height,
        words=tuple(words),
        non_upright_chars=non_upright,
    )
