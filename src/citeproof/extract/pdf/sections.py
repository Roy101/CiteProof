"""Reference-section location: i18n heading regex table (last match wins), end by heading style,
font filter, caption/table filter.

As in docs/research/08 section 2.5, over the reading-ordered lines of
:class:`~citeproof.extract.pdf.layout.DocumentLayout`:

* **Start.** A line whose whole text is a reference heading in one of the supported
  languages (optionally numbered: ``7``, ``VII.``, ``A.``). The **last** plausible match
  wins, which skips tables of contents and in-text mentions. A match is rejected (and the
  previous one tried) when it is a small label in a font the document hardly uses (a plot
  legend or axis label), or when the lines after it keep nothing that looks like a reference
  (no marker, no year). Without any plausible heading, a run of ``[1]``, ``[2]``, ``[3]``
  ... markers towards the end of the document is taken as a list without a printed heading
  (REVTeX); the section then carries ``reference_heading_missing``.
* **End.** The first later line that is (a) set in the heading's style (font and size)
  while the reference text uses a different style (and lines in the heading's style carry
  less than ``heading_style_body_pct``, 10 %, of the first entries' text), (b) larger than
  both the reference text and the heading, (c) an appendix-like heading (``Appendix``, ``Supplementary``,
  ``A Xxx``) in the heading font, or a keyword heading (``Supplementary Materials``) set
  larger than the entries, or (d) in a numbered list, the first line of an author biography
  (``Name Name received the ... degree``, IEEE journals). Without such a line the section runs
  to the end of the document. An end found only by rule (b) carries ``section_end_uncertain``.
* **Filter.** Inside the section only lines within 0.3 pt of the modal reference size are
  kept. Float captions, table rows, full-width float blocks of multi-column layouts and
  lines set in a math font are excluded as well; every excluded line is listed with its
  cause.

The section's reasons collect ``column_order_uncertain`` from its lines (kept or excluded),
``math_font_line_skipped`` when a math line was skipped and ``section_end_uncertain``.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Final

from citeproof.core.diagnostics import diagnostic
from citeproof.core.refparse.reasons import checked_reasons
from citeproof.extract.pdf.chars import font_base_name
from citeproof.extract.pdf.layout import CAPTION_RE, DocumentLayout, is_table_row
from citeproof.extract.pdf.lines import Line
from citeproof.model.fields import Diagnostic

__all__ = [
    "END_RE",
    "HEADING_RE",
    "EndRule",
    "ExcludedLine",
    "ExclusionCause",
    "ReferenceSection",
    "SectionConfig",
    "SectionResult",
    "find_reference_section",
    "heading_text",
    "is_reference_heading",
    "locate_reference_section",
]

#: Reference headings (whole line, case-insensitive), optionally numbered.
HEADING_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:(?:[0-9]+|[IVXLC]+|[A-Z])\.?\s+)?"
    r"(?:references?(?:\s+cited)?|reference\s+list|bibliography|literature\s+cited|works\s+cited|"
    r"cited\s+literature|literatur(?:verzeichnis)?|r[ée]f[ée]rences(?:\s+bibliographiques)?|bibliographie|"
    r"referencias(?:\s+bibliogr[áa]ficas)?|bibliograf[íi]a|riferimenti(?:\s+bibliografici)?|"
    r"refer[êe]ncias(?:\s+bibliogr[áa]ficas)?|literatuur(?:lijst)?|litteratur|kirjallisuus|"
    r"bibliografia|piśmiennictwo|literatura|список\s+литературы|литература|"
    r"参考文献|参考资料|참고\s*문헌|文献)\s*:?$",
    re.IGNORECASE,
)
#: Headings that end a reference section when set in the heading font.
END_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:(?:[0-9]+|[IVXLC]+)\.?\s+)?"
    r"(?:appendix|appendices|supplementary|supplemental|anhang|annexe?|ap[ée]ndice|acknowledge?ments?)"
    r"|^(?-i:[A-Z]\.?\s+[A-Z][a-z])",
    re.IGNORECASE,
)
#: The keyword half of :data:`END_RE`. A line matching only the lettered half ("A. Proofs") can
#: also be an author continuation line ("K. Schindler, ..."), so that half needs a heading style
#: that differs from the entries' style.
_KEYWORD_END_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:(?:[0-9]+|[IVXLC]+)\.?\s+)?"
    r"(?:appendix|appendices|supplementary|supplemental|anhang|annexe?|ap[ée]ndice|acknowledge?ments?)",
    re.IGNORECASE,
)
_REF_MARKER_RE: Final[re.Pattern[str]] = re.compile(r"^\[\d{1,4}\]")
_FIRST_MARKER_RE: Final[re.Pattern[str]] = re.compile(r"^\[1\]\s*\S")
_BRACKET_NUMBER_RE: Final[re.Pattern[str]] = re.compile(r"^\[(\d{1,4})\]")
_ANY_MARKER_RE: Final[re.Pattern[str]] = re.compile(r"^(?:\[[^\]\s]{1,12}\]|\d{1,4}\.?\s)")
_YEAR_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\d)(?:1[5-9]\d\d|20\d\d)(?!\d)")
_LETTER_SPACED_RE: Final[re.Pattern[str]] = re.compile(r"^(?:\w\s){3,}\w$")
_SPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")
#: The first line of an author biography (IEEE journals print them after the references).
_BIOGRAPHY_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:(?:[A-Z][a-z\u00e0-\u024f'\u2019\-]+|[A-Z]\.(?:-[A-Z]\.)?)\s+){1,3}[A-Z][a-z\u00e0-\u024f'\u2019\-]+\s+"
    r"(?:\([^)]{0,30}\)\s+)?"
    r"(?:received|obtained|graduated|is\s+(?:currently|now)|was\s+born|joined|completed|holds"
    r"|is\s+(?:an?|the)\s+(?:[\w-]+\s+){0,3}?(?:professor|lecturer|researcher|scientist|engineer|student"
    r"|director|fellow|member|head|chair|candidate|manager|founder|postdoc\w*))\b"
)


@dataclass(frozen=True, slots=True)
class SectionConfig:
    """Section thresholds (sizes in centipoints)."""

    size_tolerance: int = 30
    size_sample_lines: int = 40
    larger_margin: int = 50
    heading_max_len: int = 80
    larger_max_len: int = 120
    #: A heading candidate in a font carrying less than this share (per mille) of the
    #: document's glyphs and smaller than the body text is a figure label, not a heading.
    rare_font_per_mille: int = 20
    #: The heading-style end rule is off when lines in the heading's style carry this share
    #: (percent) of the first entries' text or more.
    heading_style_body_pct: int = 10
    #: Kept lines inspected for reference-like content (a marker or a year).
    plausibility_lines: int = 12
    #: Headingless lists: at least this many ``[n]`` markers in sequence.
    headingless_min_sequence: int = 3


SECTION_DEFAULTS: Final[SectionConfig] = SectionConfig()


class EndRule(StrEnum):
    """How the end of the section was found."""

    HEADING_STYLE = "heading_style"
    LARGER_FONT = "larger_font"
    APPENDIX_HEADING = "appendix_heading"
    BIOGRAPHY = "biography"
    DOCUMENT_END = "document_end"


class ExclusionCause(StrEnum):
    """Why a line inside the section is not reference text."""

    FONT_SIZE = "font_size"
    CAPTION = "caption"
    TABLE_ROW = "table_row"
    FULL_WIDTH_BLOCK = "full_width_block"
    MATH_FONT = "math_font"


@dataclass(frozen=True, slots=True)
class ExcludedLine:
    line: Line
    cause: ExclusionCause


@dataclass(frozen=True, slots=True)
class ReferenceSection:
    """The located reference section.

    ``heading`` is None for a list without a printed heading; ``start`` is then the position
    of its first line. ``start`` is the reading position (``Line.order``) of the heading and ``end`` the
    position of the first line after the section (exclusive; the number of lines when the
    section runs to the end). ``lines`` are the kept reference lines in reading order.
    """

    heading: Line | None
    start: int
    end: int
    end_rule: EndRule
    end_line: Line | None
    body_size: int
    lines: tuple[Line, ...]
    excluded: tuple[ExcludedLine, ...]
    reasons: tuple[str, ...] = ()
    #: Later heading matches that were rejected (figure labels, empty sections), latest first.
    rejected: tuple[Line, ...] = ()

    @property
    def pages(self) -> tuple[int, ...]:
        return tuple(sorted({ln.page for ln in self.lines}))


@dataclass(frozen=True, slots=True)
class SectionResult:
    section: ReferenceSection | None
    diagnostics: tuple[Diagnostic, ...] = ()


def heading_text(text: str) -> str:
    """Heading text for matching: NFKC, collapsed spaces, letter-spacing undone."""
    t = _SPACE_RE.sub(" ", unicodedata.normalize("NFKC", text)).strip()
    if _LETTER_SPACED_RE.match(t):
        t = t.replace(" ", "")
    return t


def is_reference_heading(text: str) -> bool:
    return HEADING_RE.match(heading_text(text)) is not None


def _modal_size(lines: Sequence[Line]) -> int:
    counts: Counter[int] = Counter()
    for ln in lines:
        counts[ln.size] += ln.char_count
    return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]


def _find_end(
    lines: Sequence[Line], start: int, body_size: int, cfg: SectionConfig
) -> tuple[int, EndRule, Line | None]:
    head = lines[start]
    body_styles: Counter[tuple[str, int]] = Counter()
    for ln in lines[start + 1 : start + 1 + cfg.size_sample_lines]:
        body_styles[ln.style] += ln.char_count
    # The style rule needs a heading style that differs from the entries' style (an IEEE
    # small-caps heading is set in the entry font and size, so it cannot end the section).
    dominant = max(body_styles.items(), key=lambda kv: (kv[1], kv[0]))[0] if body_styles else None
    # Nor can a heading style that the entries themselves use for a real share of their text
    # (a SIAM heading in the roman entry font: a continuation line "2020." is in that style).
    body_total = sum(body_styles.values())
    heavy = {st for st, c in body_styles.items() if 100 * c >= cfg.heading_style_body_pct * body_total}
    if dominant is not None:
        heavy.add(dominant)
    style_rule = head.style not in heavy
    seen_marker = False
    for j in range(start + 1, len(lines)):
        ln = lines[j]
        t = ln.text.strip()
        if _REF_MARKER_RE.match(t):
            seen_marker = True
        elif seen_marker and _BIOGRAPHY_RE.match(t):
            return j, EndRule.BIOGRAPHY, ln
        if (
            style_rule
            and ln.style == head.style
            and len(t) < cfg.heading_max_len
            and not _REF_MARKER_RE.match(t)
        ):
            return j, EndRule.HEADING_STYLE, ln
        if (
            END_RE.match(t)
            and (_KEYWORD_END_RE.match(t) or ln.style not in heavy)
            and ln.font_base == head.font_base
            and ln.size >= head.size - 10
            and len(t) < cfg.heading_max_len
        ):
            return j, EndRule.APPENDIX_HEADING, ln
        if (
            _KEYWORD_END_RE.match(t)
            and len(t) < cfg.heading_max_len
            and ln.style not in heavy
            and ln.size > body_size + cfg.size_tolerance
        ):
            # "Supplementary Materials" set larger than the entries but smaller than the heading
            return j, EndRule.APPENDIX_HEADING, ln
        if ln.size > max(body_size, head.size) + cfg.larger_margin and len(t) < cfg.larger_max_len:
            return j, EndRule.LARGER_FONT, ln
    return len(lines), EndRule.DOCUMENT_END, None


def _collect(
    lines: Sequence[Line], first: int, end: int, body_size: int, cfg: SectionConfig
) -> tuple[list[Line], list[ExcludedLine], set[str]]:
    kept: list[Line] = []
    excluded: list[ExcludedLine] = []
    reasons: set[str] = set()
    for ln in lines[first:end]:
        reasons.update(r for r in ln.reasons if r == "column_order_uncertain")
        t = ln.text.strip()
        cause: ExclusionCause | None = None
        if ln.full_width_block:
            cause = ExclusionCause.FULL_WIDTH_BLOCK
        elif ln.math:
            cause = ExclusionCause.MATH_FONT
            reasons.add("math_font_line_skipped")
        elif abs(ln.size - body_size) > cfg.size_tolerance:
            cause = ExclusionCause.FONT_SIZE
        elif CAPTION_RE.match(t):
            cause = ExclusionCause.CAPTION
        elif not _REF_MARKER_RE.match(t) and is_table_row(t):
            cause = ExclusionCause.TABLE_ROW
        if cause is None:
            kept.append(ln)
        else:
            excluded.append(ExcludedLine(ln, cause))
    return kept, excluded, reasons


def _section_at(lines: Sequence[Line], start: int, cfg: SectionConfig) -> ReferenceSection:
    head = lines[start]
    sample = [ln for ln in lines[start + 1 : start + 1 + cfg.size_sample_lines] if not ln.full_width_block]
    body_size = _modal_size(sample or lines[start + 1 : start + 2])
    end, rule, end_line = _find_end(lines, start, body_size, cfg)
    kept, excluded, reasons = _collect(lines, start + 1, end, body_size, cfg)
    if rule is EndRule.LARGER_FONT:
        reasons.add("section_end_uncertain")
    return ReferenceSection(
        heading=head,
        start=head.order if head.order >= 0 else start,
        end=end_line.order if end_line is not None and end_line.order >= 0 else end,
        end_rule=rule,
        end_line=end_line,
        body_size=body_size,
        lines=tuple(kept),
        excluded=tuple(excluded),
        reasons=checked_reasons(reasons),
    )


def _font_shares(lines: Sequence[Line]) -> tuple[Counter[str], int]:
    counts: Counter[str] = Counter()
    for ln in lines:
        for w in ln.words:
            counts[font_base_name(w.font)] += w.char_count
    return counts, sum(counts.values())


def _looks_like_references(section: ReferenceSection, cfg: SectionConfig) -> bool:
    """At least one of the first kept lines starts with a marker or holds a year."""
    sample = section.lines[: cfg.plausibility_lines]
    return any(_ANY_MARKER_RE.match(ln.text.strip()) or _YEAR_RE.search(ln.text) for ln in sample)


def _plausible(
    section: ReferenceSection,
    doc_size: int,
    fonts: Counter[str],
    total: int,
    cfg: SectionConfig,
) -> bool:
    head = section.heading
    if head is None or not section.lines:
        return False
    sample = section.lines[: cfg.plausibility_lines]
    if (
        _ANY_MARKER_RE.match(sample[0].text.strip())
        or sum(1 for ln in sample if _YEAR_RE.search(ln.text)) >= 3
    ):
        return True  # a list follows: even a heading in a rare font (IEEE sans) is real
    share = 1000 * fonts.get(head.font_base, 0) // max(total, 1)
    if head.size < doc_size - cfg.size_tolerance and share < cfg.rare_font_per_mille:
        return False  # a small label in a figure font
    return _looks_like_references(section, cfg)


def _headingless(lines: Sequence[Line], cfg: SectionConfig) -> ReferenceSection | None:
    """The last run of ``[1]``, ``[2]``, ``[3]`` ... line markers, as a list without a heading."""
    texts = [ln.text.strip() for ln in lines]
    for i in range(len(lines) - 1, -1, -1):
        ln = lines[i]
        if ln.math or not _FIRST_MARKER_RE.match(texts[i]):
            continue
        expect, hits = 2, 1
        for t in texts[i + 1 :]:
            m = _BRACKET_NUMBER_RE.match(t)
            if m is not None and int(m.group(1)) == expect:
                hits += 1
                expect += 1
        if hits < cfg.headingless_min_sequence:
            continue
        sample = [x for x in lines[i : i + cfg.size_sample_lines] if not x.full_width_block]
        body_size = _modal_size(sample or [ln])
        end, rule, end_line = len(lines), EndRule.DOCUMENT_END, None
        for j in range(i + 1, len(lines)):
            cand = lines[j]
            t = texts[j]
            if (
                _KEYWORD_END_RE.match(t)
                and cand.size > body_size + cfg.size_tolerance
                and len(t) < cfg.heading_max_len
            ):
                end, rule, end_line = j, EndRule.APPENDIX_HEADING, cand
                break
            if cand.size > body_size + cfg.larger_margin and len(t) < cfg.larger_max_len and not cand.math:
                end, rule, end_line = j, EndRule.LARGER_FONT, cand
                break
        kept, excluded, reasons = _collect(lines, i, end, body_size, cfg)
        reasons.add("reference_heading_missing")
        if rule is EndRule.LARGER_FONT:
            reasons.add("section_end_uncertain")
        return ReferenceSection(
            heading=None,
            start=ln.order if ln.order >= 0 else i,
            end=end_line.order if end_line is not None and end_line.order >= 0 else end,
            end_rule=rule,
            end_line=end_line,
            body_size=body_size,
            lines=tuple(kept),
            excluded=tuple(excluded),
            reasons=checked_reasons(reasons),
        )
    return None


def find_reference_section(
    lines: Sequence[Line], cfg: SectionConfig = SECTION_DEFAULTS
) -> ReferenceSection | None:
    """Locate the reference section in reading-ordered ``lines`` (``None`` when there is none)."""
    candidates = [
        i
        for i, ln in enumerate(lines)
        if i + 1 < len(lines) and not ln.math and is_reference_heading(ln.text)
    ]
    rejected: list[Line] = []
    if candidates:
        doc_size = _modal_size(lines)
        fonts, total = _font_shares(lines)
        for start in reversed(candidates):
            section = _section_at(lines, start, cfg)
            if _plausible(section, doc_size, fonts, total, cfg):
                return replace(section, rejected=tuple(rejected))
            rejected.append(lines[start])
    fallback = _headingless(lines, cfg)
    if fallback is not None:
        return replace(fallback, rejected=tuple(rejected))
    return None


def locate_reference_section(layout: DocumentLayout, cfg: SectionConfig = SECTION_DEFAULTS) -> SectionResult:
    """:func:`find_reference_section` over a document layout, with ``pdf.no_reference_section``
    and one ``pdf.reference_heading_rejected`` per rejected heading match."""
    section = find_reference_section(layout.lines, cfg)
    if section is None:
        rejected = _rejected_all(layout.lines)
        return SectionResult(None, (*_rejected_diags(rejected), diagnostic("pdf.no_reference_section")))
    return SectionResult(section, _rejected_diags(section.rejected))


def _rejected_all(lines: Sequence[Line]) -> tuple[Line, ...]:
    return tuple(
        ln
        for i, ln in reversed(list(enumerate(lines)))
        if i + 1 < len(lines) and not ln.math and is_reference_heading(ln.text)
    )


def _rejected_diags(rejected: Sequence[Line]) -> tuple[Diagnostic, ...]:
    return tuple(
        diagnostic(
            "pdf.reference_heading_rejected",
            {"text": heading_text(ln.text)[:40], "page": str(ln.page)},
        )
        for ln in rejected
    )
