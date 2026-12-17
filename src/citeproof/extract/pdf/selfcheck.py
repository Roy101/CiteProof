"""Self-consistency diagnostics: labels != 1..N, ref count vs cite.* count, uncited refs, citations
> N, overlong entries, excluded lines, ambiguous de-hyphenations.

This module also assembles the whole rule-based extraction of one PDF
(:func:`extract_pdf`, ARCHITECTURE.md section 13), because the self-check is its last step
and needs every intermediate result:

1. layout and reading order (:mod:`~citeproof.extract.pdf.layout`), reference section
   (:mod:`~citeproof.extract.pdf.sections`);
2. hyperref anchors (:mod:`~citeproof.extract.pdf.anchors`) and entry splitting
   (:mod:`~citeproof.extract.pdf.splitter`);
3. per entry: superscript markup removed, lines joined and de-hyphenated
   (:mod:`~citeproof.extract.pdf.joiner`), a trailing back-reference page list removed;
4. style detection and field grammars over the whole list (:mod:`citeproof.core.refparse`);
   line-break decisions that fall inside the DOI or the title become alternative readings;
5. in-text citations (:mod:`~citeproof.extract.pdf.citations`);
6. the self-checks below.

Self-checks (each a registered diagnostic; entry reasons where they concern one entry):

* printed numbers that are not the sequence 1..N: ``pdf.numbering_gap`` (``numbering_gap``);
* number of entries different from the number of ``cite.*`` destinations:
  ``pdf.selfcheck.anchor_count``;
* entries never cited: ``pdf.selfcheck.uncited_reference``;
* entries longer than ``max_entry_chars`` (450): ``pdf.selfcheck.entry_too_long``
  (``entry_too_long``);
* lines excluded inside the section, and lines before the first entry:
  ``pdf.selfcheck.excluded_lines``;
* ambiguous line-end hyphenations: ``pdf.selfcheck.dehyphenation_ambiguous``
  (``dehyphenation_ambiguous``).

Citations to numbers above N and superscripts that may be footnote marks are reported by
the citation finder.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Final, Literal

from pydantic import Field

from citeproof.core.diagnostics import diagnostic
from citeproof.core.refparse.authors import ParsedField, ParsedReference, make_uncertainty
from citeproof.core.refparse.detect import StyleDetection, detect_style, parse_reference_list
from citeproof.core.refparse.reasons import checked_reasons
from citeproof.extract.pdf.anchors import ANCHOR_DEFAULTS, AnchorConfig, cite_links, locate_anchors
from citeproof.extract.pdf.chars import Rect, font_base_name
from citeproof.extract.pdf.citations import (
    CITATION_DEFAULTS,
    CitationConfig,
    PdfCitation,
    ReferenceInfo,
    find_citations,
)
from citeproof.extract.pdf.joiner import (
    JoinDecision,
    JoinedText,
    WordList,
    WordListRef,
    join_lines,
    strip_superscripts,
)
from citeproof.extract.pdf.layout import LAYOUT_DEFAULTS, DocumentLayout, LayoutConfig, analyze_layout
from citeproof.extract.pdf.lines import Line
from citeproof.extract.pdf.raw import PdfStatus, RawPdf, diagnostic_sort_key
from citeproof.extract.pdf.sections import SECTION_DEFAULTS, SectionConfig, locate_reference_section
from citeproof.extract.pdf.splitter import SPLIT_DEFAULTS, EntryLines, SplitConfig, SplitMode, split_entries
from citeproof.model.base import CPModel, Sha256Hex
from citeproof.model.enums import Confidence
from citeproof.model.fields import Alternative, Diagnostic, FieldValue, Uncertainty
from citeproof.model.location import PdfRegion

__all__ = [
    "EXTRACTION_FORMAT_VERSION",
    "EXTRACT_DEFAULTS",
    "ExtractConfig",
    "ExtractedEntry",
    "ExtractionStatus",
    "PdfExtraction",
    "check_anchor_count",
    "check_dehyphenation",
    "check_excluded",
    "check_numbering",
    "check_overlong",
    "check_uncited",
    "extract_pdf",
    "font_style",
    "strip_backref",
    "title_crosses_typeface",
]

EXTRACTION_FORMAT_VERSION: Literal[1] = 1

ExtractionStatus = Literal["ok", "unread", "no_text_layer", "no_reference_section", "no_entries"]

#: "Cited on page(s) 3, 5", "Cited on pp. 3 and 5", "(cited on p. 3)".
_BACKREF_TEXT_RE: Final = re.compile(
    r"[\s,;]*\(?\s*cited\s+on\s+(?:pages?|pp?\.)\s*\d{1,4}(?:\s*(?:,|and|&|[-\u2013])\s*\d{1,4})*\.?\s*\)?\.?\s*$",
    re.IGNORECASE,
)
#: A printed bracket label of an author-year or alphabetic list: "[Bahdanau et al., 2015] ", "[Knu84] ".
_BRACKET_LABEL_RE: Final = re.compile(r"^\[([^\[\]]{1,80})\]\s+")
_LABEL_RULE: Final = "pdf.splitter.bracket_label@1"
#: A bare trailing page list after the final full stop: "... 2013. 6, 7".
_BACKREF_BARE_RE: Final = re.compile(r"(?<=\.)\s+(\d{1,4}(?:\s*,\s*\d{1,4})*)\s*$")


@dataclass(frozen=True, slots=True)
class ExtractConfig:
    layout: LayoutConfig = LAYOUT_DEFAULTS
    section: SectionConfig = SECTION_DEFAULTS
    split: SplitConfig = SPLIT_DEFAULTS
    anchors: AnchorConfig = ANCHOR_DEFAULTS
    citations: CitationConfig = CITATION_DEFAULTS
    max_entry_chars: int = 450
    max_entries: int = 5000


EXTRACT_DEFAULTS: Final[ExtractConfig] = ExtractConfig(anchors=ANCHOR_DEFAULTS)


class ExtractedEntry(CPModel):
    """One reference as extracted: text, place on the page, parsed fields and decisions.

    ``raw_text`` is the joined, de-hyphenated entry text; field ``text_span`` values are
    code-point offsets into it. ``regions`` holds one box per line piece (per page and column).
    """

    ordinal: int = Field(ge=1)
    label: str | None = None
    number: int | None = None
    key: str | None = Field(default=None, description="Citation key from the hyperref anchor, when present.")
    raw_text: str
    page: int = Field(ge=1)
    page_label: str | None = None
    regions: tuple[PdfRegion, ...] = ()
    style: str
    style_family: str
    entry_type: str | None = None
    year_suffix: str | None = None
    fields: tuple[FieldValue, ...] = ()
    decisions: tuple[JoinDecision, ...] = ()
    uncertainty: Uncertainty = Uncertainty()

    def value(self, name: str) -> str | None:
        for f in self.fields:
            if f.name == name:
                return f.value
        return None


class PdfExtraction(CPModel):
    """The rule-based extraction of one PDF: entries, citations and self-check diagnostics."""

    format_version: Literal[1] = EXTRACTION_FORMAT_VERSION
    pdf_sha256: Sha256Hex
    status: ExtractionStatus
    wordlist: WordListRef
    page_count: int = Field(ge=0)
    heading: str | None = None
    heading_page: int | None = None
    split_mode: str | None = None
    anchors: int = Field(default=0, ge=0, description="Number of hyperref cite.* destinations.")
    anchors_agree: bool | None = None
    style: str | None = None
    style_family: str | None = None
    style_confidence: Confidence | None = None
    entries: tuple[ExtractedEntry, ...] = ()
    citations: tuple[PdfCitation, ...] = ()
    excluded_lines: int = Field(default=0, ge=0)
    diagnostics: tuple[Diagnostic, ...] = ()
    reasons: tuple[str, ...] = ()


# -- self-checks ------------------------------------------------------------------------------------


def check_numbering(numbers: Sequence[int | None]) -> Diagnostic | None:
    """``pdf.numbering_gap`` when printed numbers are present and differ from 1..N."""
    if not numbers or all(n is None for n in numbers):
        return None
    expected = list(range(1, len(numbers) + 1))
    found = [n if n is not None else 0 for n in numbers]
    if found == expected:
        return None
    for i, (e, f) in enumerate(zip(expected, found, strict=True)):
        if e != f:
            return diagnostic(
                "pdf.numbering_gap",
                {"count": str(len(numbers)), "expected": str(expected[i]), "found": str(f) if f else "none"},
            )
    return None  # pragma: no cover - lists of equal length differ somewhere


def check_anchor_count(entries: int, anchors: int) -> Diagnostic | None:
    if anchors == 0 or anchors == entries:
        return None
    return diagnostic("pdf.selfcheck.anchor_count", {"count": str(entries), "anchors": str(anchors)})


def check_uncited(
    labels: Sequence[str], cited: set[int], uncheckable: set[int] | None = None
) -> list[Diagnostic]:
    """One diagnostic per entry (1-based position) that no citation names.

    Entries in ``uncheckable`` (an author-year entry whose own parse has no first author or
    no year, so no citation pattern exists for it) are not reported as uncited; one
    ``pdf.selfcheck.uncited_not_checkable`` diagnostic counts them instead.
    """
    skip = uncheckable or set()
    out = [
        diagnostic("pdf.selfcheck.uncited_reference", {"label": label})
        for i, label in enumerate(labels, 1)
        if i not in cited and i not in skip
    ]
    unchecked = sorted(i for i in skip if i not in cited)
    if unchecked:
        out.append(
            diagnostic(
                "pdf.selfcheck.uncited_not_checkable",
                {"count": str(len(unchecked)), "labels": ", ".join(labels[i - 1] for i in unchecked[:10])},
            )
        )
    return out


def check_overlong(labels: Sequence[str], texts: Sequence[str], limit: int) -> list[tuple[int, Diagnostic]]:
    out: list[tuple[int, Diagnostic]] = []
    for i, (label, text) in enumerate(zip(labels, texts, strict=True)):
        if len(text) > limit:
            out.append(
                (
                    i,
                    diagnostic(
                        "pdf.selfcheck.entry_too_long",
                        {"label": label, "length": str(len(text)), "limit": str(limit)},
                    ),
                )
            )
    return out


def check_excluded(count: int) -> Diagnostic | None:
    return diagnostic("pdf.selfcheck.excluded_lines", {"count": str(count)}) if count else None


def check_dehyphenation(decisions: Sequence[JoinDecision]) -> Diagnostic | None:
    n = sum(1 for d in decisions if d.ambiguous and d.kind != "url_continued")
    return diagnostic("pdf.selfcheck.dehyphenation_ambiguous", {"count": str(n)}) if n else None


def strip_backref(text: str) -> tuple[str, bool]:
    """Remove a trailing back-reference list (``Cited on pages 3, 5.``) from an entry text.

    A bare page list after the last full stop (``... 2013. 6, 7``) is removed only when the
    caller has confirmed it by back-reference links; see :func:`extract_pdf`.
    """
    m = _BACKREF_TEXT_RE.search(text)
    if m is None or m.start() == 0:
        return text, False
    return text[: m.start()].rstrip(), True


# -- assembly ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Joined:
    entry: EntryLines
    joined: JoinedText
    text: str
    decisions: tuple[JoinDecision, ...]
    backref: bool
    styles: tuple[str, ...] = ()
    symbols: tuple[bool, ...] = ()


_ITALIC_RE: Final = re.compile(
    r"(?i)italic|oblique|ital$|[-_]it$|^(?:cm|sf|ec|tc|lm)(?:ti|sl|bxti|bxsl|itt)\d|libertinet?b?i$"
)
_MONO_RE: Final = re.compile(r"(?i)mono|courier|typewriter|^(?:cm|sf|ec|tc|lm)tt\d|^(?:cm|sf)itt")


def font_style(font: str) -> str:
    """Coarse typeface class of a font: ``italic``, ``mono`` or ``roman``."""
    base = font_base_name(font)
    if _MONO_RE.search(base):
        return "mono"
    if _ITALIC_RE.search(base):
        return "italic"
    return "roman"


#: Math fonts of symbols, operators, delimiters and extensible glyphs (base names). Their
#: Unicode maps are unreliable for letters: ``TeX-matha`` maps the parentheses of
#: ``SL(2, C)`` to ``p`` and ``q``. Math italic and blackboard letters (``CMMI``, ``MSBM``)
#: are real letters and are not listed.
_SYMBOL_FONT_RE: Final = re.compile(
    r"^(?:CMSY|CMBSY|CMEX|MSAM|LASY|WASY|STMARY|ESINT|MNSYMBOL|TXSY|TXEX|PXSY|PXEX|Symbol"
    r"|LMMathSymbols|LMMathExtension|TeX-math)",
    re.IGNORECASE,
)


def is_symbol_font(font: str) -> bool:
    """True for a math symbol, delimiter or extension font (see :data:`_SYMBOL_FONT_RE`)."""
    return _SYMBOL_FONT_RE.match(font_base_name(font)) is not None


def _char_styles(entry: EntryLines, maps: Sequence[tuple[int, ...]], joined: JoinedText) -> tuple[str, ...]:
    """Typeface class of every code point of the joined text (``""`` for join spaces)."""
    return _char_classes(entry, maps, joined, font_style)


def _char_symbols(entry: EntryLines, maps: Sequence[tuple[int, ...]], joined: JoinedText) -> tuple[bool, ...]:
    """For every code point of the joined text: was it set in a math symbol font?"""
    marks = _char_classes(entry, maps, joined, lambda f: "s" if is_symbol_font(f) else "")
    return tuple(m == "s" for m in marks)


def _char_classes(
    entry: EntryLines, maps: Sequence[tuple[int, ...]], joined: JoinedText, classify: Callable[[str], str]
) -> tuple[str, ...]:
    """``classify(font)`` of every code point of the joined text (``""`` for join spaces)."""
    per_line: list[list[str]] = []
    for ln in entry.lines:
        styles = [""] * len(ln.text)
        for w, (ws, we) in zip(ln.words, ln.word_spans, strict=True):
            cls = classify(w.font)
            for k in range(ws, min(we, len(styles))):
                styles[k] = cls
        per_line.append(styles)
    out = [""] * len(joined.text)
    for seg in joined.segments:
        idx = maps[seg.source]
        line_styles = per_line[seg.source]
        for k in range(seg.end - seg.start):
            ci = seg.src_start + k
            if ci < len(idx) and idx[ci] < len(line_styles):
                out[seg.start + k] = line_styles[idx[ci]]
    return tuple(out)


def title_crosses_typeface(text: str, styles: Sequence[str], span: tuple[int, int]) -> bool:
    """True when the title span switches typeface exactly once, at a punctuation boundary.

    A title that runs from roman into an italic container (``Title. J. Amer. Statist``), or
    from an italic book title into roman publication data (``System, 2nd ed. Reading``),
    crossed a field boundary. An italic word inside a roman title switches twice and is not
    flagged.
    """
    s, e = span
    runs: list[tuple[str, int, int]] = []
    for i in range(max(0, s), min(e, len(text), len(styles))):
        cls = styles[i]
        if not cls or text[i].isspace():
            continue
        if runs and runs[-1][0] == cls:
            runs[-1] = (cls, runs[-1][1], i + 1)
        else:
            runs.append((cls, i, i + 1))
    if len(runs) != 2:
        return False
    first, second = runs
    left = text[first[1] : first[2]].rstrip()
    right = text[second[1] : second[2]].lstrip()
    if min(sum(1 for c in right if c.isalnum()), sum(1 for c in left if c.isalnum())) < 2:
        return False
    return left[-1:] in ".,:;" or right[:1] in ".,:;"


def _entry_regions(lines: Sequence[Line]) -> tuple[PdfRegion, ...]:
    pieces: dict[tuple[int, int], Rect] = {}
    order: list[tuple[int, int]] = []
    for ln in lines:
        k = (ln.page, ln.column)
        r = Rect.union_all(w.region for w in ln.words)
        if k in pieces:
            pieces[k] = pieces[k].union(r)
        else:
            pieces[k] = r
            order.append(k)
    return tuple(PdfRegion(page=k[0], bbox=pieces[k].to_bbox()) for k in order)


def _page_backref_links(raw: RawPdf, layout: DocumentLayout) -> dict[int, list[Rect]]:
    """Text-frame boxes of links to ``page.N`` destinations (hyperref ``backref``), per page."""
    out: dict[int, list[Rect]] = {}
    for p in raw.pages:
        pl = layout.page(p.number)
        if pl is None:
            continue
        for a in p.links:
            if a.dest_name is not None and a.dest_name.startswith("page."):
                out.setdefault(p.number, []).append(
                    pl.transform.rect(Rect(a.bbox.x0, a.bbox.top, a.bbox.x1, a.bbox.bottom))
                )
    return out


def _bare_backref(text: str, last: Line, backrefs: dict[int, list[Rect]], pages: int) -> str | None:
    """The text without a bare trailing page list that sits on back-reference links."""
    m = _BACKREF_BARE_RE.search(text)
    if m is None:
        return None
    nums = [int(x) for x in re.findall(r"\d+", m.group(1))]
    if not nums or any(n < 1 or n > pages for n in nums):
        return None
    rects = backrefs.get(last.page, [])
    if not rects:
        return None
    covered = sum(
        1
        for w in last.words
        if w.text.strip(",").isdigit()
        and any(w.x0 < r.x1 and r.x0 < w.x1 and w.top < r.bottom and r.top < w.bottom for r in rects)
    )
    if covered < len(nums):
        return None
    return text[: m.start()].rstrip()


def _join_entry(entry: EntryLines, words: WordList, backrefs: dict[int, list[Rect]], pages: int) -> _Joined:
    stripped_lines = [strip_superscripts(ln.text) for ln in entry.lines]
    texts = [t for t, _ in stripped_lines]
    joined = join_lines(texts, words)
    maps = [m for _, m in stripped_lines]
    styles = _char_styles(entry, maps, joined)
    symbols = _char_symbols(entry, maps, joined)
    text, stripped = strip_backref(joined.text)
    if not stripped:
        bare = _bare_backref(text, entry.lines[-1], backrefs, pages)
        if bare is not None:
            text, stripped = bare, True
    decisions = tuple(d for d in joined.decisions if d.offset < len(text))
    return _Joined(entry, joined, text, decisions, stripped, styles, symbols)


def _label_of(entry: EntryLines, parsed: ParsedReference, ordinal: int) -> str:
    lab = parsed.value("label")
    if lab:
        return lab
    if entry.number is not None:
        return str(entry.number)
    if entry.key is not None:
        return entry.key
    return f"#{ordinal}"


#: Fields whose words are names: a hyphen kept before a capital there is a real hyphen
#: (``Jean-Pierre``, ``Martínez-Muñoz``), so that decision does not make them uncertain.
_NAME_FIELDS: Final = frozenset({"author", "editor"})


def _uncertain_for(name: str, d: JoinDecision) -> bool:
    """Does the ambiguous decision ``d`` leave the value of field ``name`` uncertain?"""
    if d.kind == "url_continued":
        return False
    return not (name in _NAME_FIELDS and d.kind == "dash_kept")


def _with_alternatives(
    parsed: ParsedReference, text: str, decisions: Sequence[JoinDecision]
) -> tuple[ParsedReference, set[str]]:
    """Turn line-break decisions inside the DOI or the title into alternative readings.

    A field with an ambiguous decision inside is at most MEDIUM: the text supports two
    readings and nothing in it decides between them (names keep HIGH across a hyphen kept
    before a capital letter, which is a real hyphen in a name).
    """
    entry_reasons: set[str] = set()
    if any(d.ambiguous and d.kind != "url_continued" for d in decisions):
        entry_reasons.add("dehyphenation_ambiguous")
    fields: list[ParsedField] = []
    changed = False
    for f in parsed.fields:
        if f.span is None or f.value is None:
            fields.append(f)
            continue
        s, e = f.span
        inside = [d for d in decisions if d.ambiguous and s < d.offset < e + 1 and d.alternative is not None]
        if not inside:
            fields.append(f)
            continue
        reasons = set(f.uncertainty.reasons)
        alts = list(f.uncertainty.alternatives)
        confidence = f.uncertainty.confidence
        if f.name == "doi":
            for d in inside:
                alt = _alternative_doi(text, f.span, f.value, d)
                if alt and alt != f.value and all(a.reading != alt for a in alts):
                    alts.append(Alternative(reading=alt))
            if len(alts) > len(f.uncertainty.alternatives):
                reasons.add("doi_reading_alternatives")
                if confidence.rank > Confidence.MEDIUM.rank:
                    confidence = Confidence.MEDIUM
        elif f.name == "title":
            for d in inside:
                if d.kind == "url_continued" or d.alternative is None:
                    continue
                alt = f.value.replace(d.result, d.alternative, 1)
                if alt != f.value and all(a.reading != alt for a in alts):
                    alts.append(Alternative(reading=alt))
                reasons.add("dehyphenation_ambiguous")
        else:
            if any(d.kind != "url_continued" for d in inside):
                reasons.add("dehyphenation_ambiguous")
        # the printed text does not say which reading is right: the value is one of two,
        # so it is never reported as certain
        if (
            f.name != "doi"
            and confidence.rank > Confidence.MEDIUM.rank
            and any(_uncertain_for(f.name, d) for d in inside)
        ):
            confidence = Confidence.MEDIUM
        if (
            reasons != set(f.uncertainty.reasons)
            or len(alts) != len(f.uncertainty.alternatives)
            or confidence != f.uncertainty.confidence
        ):
            changed = True
            fields.append(replace(f, uncertainty=make_uncertainty(confidence, sorted(reasons), alts)))
        else:
            fields.append(f)
    if not changed and not entry_reasons:
        return parsed, entry_reasons
    reasons = set(parsed.uncertainty.reasons) | entry_reasons
    for f in fields:
        reasons.update(f.uncertainty.reasons)
    unc = make_uncertainty(parsed.uncertainty.confidence, sorted(reasons), parsed.uncertainty.alternatives)
    return replace(parsed, fields=tuple(fields), uncertainty=unc), entry_reasons


def _typeface_check(parsed: ParsedReference, j: _Joined) -> ParsedReference:
    """Mark a title that crosses a typeface boundary (see :func:`title_crosses_typeface`)."""
    title = parsed.field("title")
    if title is None or title.span is None or title.value is None:
        return parsed
    if not title_crosses_typeface(j.text, j.styles, title.span):
        return parsed
    u = title.uncertainty
    confidence = u.confidence if u.confidence.rank <= Confidence.MEDIUM.rank else Confidence.MEDIUM
    new_title = replace(
        title,
        uncertainty=make_uncertainty(confidence, (*u.reasons, "field_boundary_ambiguous"), u.alternatives),
    )
    fields = tuple(new_title if f is title else f for f in parsed.fields)
    pu = parsed.uncertainty
    entry_conf = pu.confidence if pu.confidence.rank <= confidence.rank else confidence
    return replace(
        parsed,
        fields=fields,
        uncertainty=make_uncertainty(entry_conf, (*pu.reasons, "field_boundary_ambiguous"), pu.alternatives),
    )


def _symbol_glyph_check(parsed: ParsedReference, j: _Joined) -> ParsedReference:
    """At most MEDIUM for a field holding a letter set in a math symbol font.

    The letter came from the font's Unicode map, which for these fonts often names a
    different character than the glyph shows (``SLp2, Cq`` for ``SL(2, C)``).
    """
    if not any(j.symbols):
        return parsed
    hit: set[str] = set()
    fields: list[ParsedField] = []
    for f in parsed.fields:
        u = f.uncertainty
        if (
            f.name == "label"
            or f.span is None
            or f.value is None
            or u.confidence.rank <= Confidence.MEDIUM.rank
            or not any(
                j.symbols[i] and j.text[i].isascii() and j.text[i].isalpha()
                for i in range(max(0, f.span[0]), min(f.span[1], len(j.text), len(j.symbols)))
            )
        ):
            fields.append(f)
            continue
        hit.add(f.name)
        fields.append(
            replace(
                f,
                uncertainty=make_uncertainty(
                    Confidence.MEDIUM, (*u.reasons, "math_symbol_glyph"), u.alternatives
                ),
            )
        )
    if not hit:
        return parsed
    pu = parsed.uncertainty
    entry_conf = pu.confidence
    if hit & {"author", "editor", "title", "year"} and entry_conf.rank > Confidence.MEDIUM.rank:
        entry_conf = Confidence.MEDIUM
    return replace(
        parsed,
        fields=tuple(fields),
        uncertainty=make_uncertainty(entry_conf, (*pu.reasons, "math_symbol_glyph"), pu.alternatives),
    )


#: A bracketed entry number inside an entry's text, between spaces: ``... scene: [31] X. Ren``.
_INLINE_MARKER_RE: Final = re.compile(r"(?<=\s)\[(\d{1,4})\](?=\s+\S)")


def _inline_marker(text: str, number: int | None) -> bool:
    """True when the entry text holds the bracketed number of another entry."""
    return any(int(m.group(1)) != number for m in _INLINE_MARKER_RE.finditer(text))


def _capped_all(parsed: ParsedReference, confidence: Confidence, reason: str) -> ParsedReference:
    """``parsed`` with every field but the label, and the entry, at most ``confidence``."""
    fields: list[ParsedField] = []
    for f in parsed.fields:
        u = f.uncertainty
        if f.name == "label" or f.value is None or u.confidence.rank <= confidence.rank:
            fields.append(f)
            continue
        fields.append(
            replace(f, uncertainty=make_uncertainty(confidence, (*u.reasons, reason), u.alternatives))
        )
    pu = parsed.uncertainty
    conf = confidence if pu.confidence.rank > confidence.rank else pu.confidence
    return replace(
        parsed,
        fields=tuple(fields),
        uncertainty=make_uncertainty(conf, (*pu.reasons, reason), pu.alternatives),
    )


def _alternative_doi(text: str, span: tuple[int, int], value: str, d: JoinDecision) -> str | None:
    """The DOI as read with the competing decision at a line break inside it.

    A break after ``.`` or ``)`` may also end the identifier there; a break after ``-`` may
    be a hyphenation hyphen, so the identifier may also be read without it.
    """
    at = text.find(value, max(0, span[0] - 1), span[1] + 1)
    if at < 0:
        return None
    pos = d.offset - at
    if not 0 < pos < len(value):
        return None
    if value[pos - 1] == ".":
        return value[: pos - 1] or None
    if value[pos - 1] == ")":
        return value[:pos]
    if value[pos - 1] in "-\u2010":
        return value[: pos - 1] + value[pos:]
    return None


def _bracket_labels(texts: Sequence[str]) -> list[int]:
    """Length of the bracket label prefix of every text (0: none) when most texts have one."""
    lens = []
    for t in texts:
        m = _BRACKET_LABEL_RE.match(t)
        lens.append(m.end() if m is not None and not m.group(1).strip().isdigit() else 0)
    with_label = sum(1 for n in lens if n)
    if with_label < 2 or 5 * with_label < 3 * len(texts):
        return [0] * len(texts)
    return lens


def _shift_span(span: tuple[int, int] | None, off: int) -> tuple[int, int] | None:
    return None if span is None else (span[0] + off, span[1] + off)


def _with_prefix(parsed: ParsedReference, text: str, off: int) -> ParsedReference:
    """``parsed`` (of ``text[off:]``) re-anchored in ``text``, with the bracket label as a field."""
    fields = [replace(f, span=_shift_span(f.span, off)) for f in parsed.fields]
    m = _BRACKET_LABEL_RE.match(text)
    assert m is not None
    fields.append(ParsedField("label", m.group(1), m.span(1), _LABEL_RULE))
    fields.sort(key=lambda f: ((f.span or (-1, -1))[0], f.name))
    authors = parsed.authors
    if authors is not None:
        authors = replace(
            authors,
            persons=tuple(replace(p, span=(p.span[0] + off, p.span[1] + off)) for p in authors.persons),
            span=(authors.span[0] + off, authors.span[1] + off),
            end=authors.end + off,
        )
    return replace(parsed, raw_text=text, fields=tuple(fields), authors=authors)


def _field_values(parsed: ParsedReference) -> tuple[FieldValue, ...]:
    return tuple(f.to_field_value() for f in parsed.fields if f.name != "label" or f.value is not None)


def _unread(
    raw: RawPdf, words: WordList, status: ExtractionStatus, diags: Sequence[Diagnostic]
) -> PdfExtraction:
    return PdfExtraction(
        pdf_sha256=raw.sha256,
        status=status,
        wordlist=words.ref,
        page_count=raw.page_count,
        diagnostics=tuple(sorted(diags, key=diagnostic_sort_key)),
    )


def extract_pdf(raw: RawPdf, words: WordList, cfg: ExtractConfig = EXTRACT_DEFAULTS) -> PdfExtraction:
    """Extract the reference list and the in-text citations of a read PDF (pure, deterministic)."""
    diags: list[Diagnostic] = list(raw.diagnostics)
    if raw.status is not PdfStatus.OK:
        return _unread(raw, words, "unread", diags)
    if not raw.has_text_layer:
        if not any(d.code == "pdf.no_text_layer" for d in diags):
            diags.append(diagnostic("pdf.no_text_layer", {"pages": str(len(raw.pages))}))
        return _unread(raw, words, "no_text_layer", diags)

    layout = analyze_layout(raw, cfg.layout)
    diags.extend(d for d in layout.diagnostics if d not in diags)
    located = locate_reference_section(layout, cfg.section)
    diags.extend(located.diagnostics)
    section = located.section
    if section is None:
        return _unread(raw, words, "no_reference_section", diags)

    anchors = locate_anchors(raw, layout, section.lines, cfg.anchors)
    split = split_entries(section.lines, anchors, cfg.split)
    diags.extend(split.diagnostics)
    entries_lines = split.entries[: cfg.max_entries]
    if not entries_lines:
        first = section.heading or (section.lines[0] if section.lines else None)
        page = first.page if first is not None else 1
        diags.append(diagnostic("pdf.no_reference_entries", {"page": str(page)}))
        return _unread(raw, words, "no_entries", diags)

    backrefs = _page_backref_links(raw, layout)
    joined = [_join_entry(e, words, backrefs, raw.page_count) for e in entries_lines]
    texts = [j.text for j in joined]
    prefixes = (
        _bracket_labels(texts)
        if not split.mode.value.startswith("numbered") and split.mode.value != "hyperref_anchor"
        else [0] * len(texts)
    )
    bodies = [t[n:] for t, n in zip(texts, prefixes, strict=True)]
    detection: StyleDetection = detect_style(bodies)
    parsed_list = [
        _with_prefix(p, t, n) if n else p
        for p, t, n in zip(parse_reference_list(bodies, detection), texts, prefixes, strict=True)
    ]

    built: list[ExtractedEntry] = []
    all_decisions: list[JoinDecision] = []
    infos: list[ReferenceInfo] = []
    labels: list[str] = []
    for i, (j, parsed) in enumerate(zip(joined, parsed_list, strict=True), 1):
        parsed2, _ = _with_alternatives(parsed, j.text, j.decisions)
        parsed2 = _typeface_check(parsed2, j)
        parsed2 = _symbol_glyph_check(parsed2, j)
        if split.mode is SplitMode.NUMBERED_BRACKET and _inline_marker(j.text, j.entry.number):
            # "[30] A. Oliva ... the scene: [31] X. Ren ...": a line of the other column was
            # read into this entry; no field of it is known
            parsed2 = _capped_all(parsed2, Confidence.LOW, "column_order_uncertain")
        elif any("column_order_uncertain" in ln.reasons for ln in j.entry.lines):
            # the order of the lines this entry was built from is not known
            parsed2 = _capped_all(parsed2, Confidence.MEDIUM, "column_order_uncertain")
        reasons = set(parsed2.uncertainty.reasons) | set(j.entry.reasons)
        for ln in j.entry.lines:
            reasons.update(r for r in ln.reasons if r in ("column_order_uncertain", "outside_page_box"))
        reasons.update(r for r in section.reasons if r == "section_end_uncertain")
        if j.backref:
            reasons.add("backref_stripped")
        label = _label_of(j.entry, parsed2, i)
        labels.append(label)
        first = j.entry.first
        pl = layout.page(first.page)
        page_label = pl.label if pl is not None else None
        confidence = parsed2.uncertainty.confidence
        built.append(
            ExtractedEntry(
                ordinal=i,
                label=label,
                number=j.entry.number,
                key=j.entry.key,
                raw_text=j.text,
                page=first.page,
                page_label=page_label,
                regions=_entry_regions(j.entry.lines),
                style=parsed2.style,
                style_family=parsed2.family,
                entry_type=parsed2.entry_type,
                year_suffix=parsed2.year_suffix,
                fields=_field_values(parsed2),
                decisions=j.decisions,
                uncertainty=Uncertainty(
                    confidence=confidence,
                    reasons=checked_reasons(reasons),
                    alternatives=parsed2.uncertainty.alternatives,
                ),
            )
        )
        all_decisions.extend(j.decisions)
        infos.append(ReferenceInfo.from_parsed(i, parsed2, j.entry.key))

    # -- self-checks on the list
    numbers = [e.number for e in entries_lines]
    numbering = check_numbering(numbers) if split.mode.value.startswith("numbered") else None
    if numbering is not None:
        diags.append(numbering)
        expected = 1
        for k, e in enumerate(built):
            if e.number is not None and e.number != expected:
                built[k] = _add_reason(e, "numbering_gap")
            expected = (e.number or expected) + 1
    anchor_diag = check_anchor_count(len(built), len(raw.cite_destinations))
    if anchor_diag is not None:
        diags.append(anchor_diag)
    for k, d in check_overlong(labels, texts, cfg.max_entry_chars):
        diags.append(d)
        built[k] = _add_reason(built[k], "entry_too_long")
    excluded = len(section.excluded)
    ex_diag = check_excluded(excluded)
    if ex_diag is not None:
        diags.append(ex_diag)
    dh = check_dehyphenation(all_decisions)
    if dh is not None:
        diags.append(dh)

    # -- citations
    body = [ln for ln in layout.lines if not (section.start <= ln.order < section.end)]
    key_to_entry = {e.key: e.ordinal for e in built if e.key is not None}
    links = cite_links(raw, layout, (section.start, section.end), cfg.anchors)
    family: Literal["numeric", "author-year", "unknown"]
    if split.mode.value.startswith("numbered") or (
        split.mode.value == "hyperref_anchor" and all(e.number is not None for e in entries_lines)
    ):
        family = "numeric"
    elif detection.family == "author-year":
        family = "author-year"
    elif detection.family in ("numeric-bracket", "numeric-dot"):
        family = "numeric"
    else:
        family = "unknown"
    label_map: dict[str, int] = {}
    if any(prefixes):
        printed = [e.label for e in built if e.label is not None]
        if all(re.fullmatch(r"[^\s,;]{1,20}", x) for x in printed) and len(set(printed)) == len(printed):
            label_map = {e.label: e.ordinal for e in built if e.label is not None}
    # In a numbered list a citation names the printed number; when the numbers are not the
    # positions 1..N (an entry merged into another, a missing entry) the two differ.
    number_map: dict[int, int] | None = None
    printed_numbers = [e.number for e in built]
    if family == "numeric" and printed_numbers and all(n is not None for n in printed_numbers):
        nums = [n for n in printed_numbers if n is not None]
        if len(set(nums)) == len(nums) and nums != list(range(1, len(nums) + 1)):
            number_map = {n: e.ordinal for n, e in zip(nums, built, strict=True)}
    cites = find_citations(
        body,
        layout,
        words,
        n_refs=max([len(built), *(number_map or {})]),
        family=family,
        references=infos,
        labels=label_map,
        links=links,
        key_to_entry=key_to_entry,
        numbers=number_map,
        cfg=cfg.citations,
    )
    diags.extend(cites.diagnostics)
    cited = {e for c in cites.citations for t in c.targets for e in t.entries}
    uncheckable = (
        {r.ordinal for r in infos if not r.families or r.year is None} if family == "author-year" else set()
    )
    diags.extend(check_uncited(labels, cited, uncheckable))

    doc_reasons: set[str] = set(section.reasons)
    for e in built:
        doc_reasons.update(e.uncertainty.reasons)
    return PdfExtraction(
        pdf_sha256=raw.sha256,
        status="ok",
        wordlist=words.ref,
        page_count=raw.page_count,
        heading=section.heading.text if section.heading is not None else None,
        heading_page=(section.heading or section.lines[0]).page,
        split_mode=split.mode.value,
        anchors=len(raw.cite_destinations),
        anchors_agree=split.anchors_agree,
        style=detection.style,
        style_family=detection.family,
        style_confidence=detection.confidence,
        entries=tuple(built),
        citations=cites.citations,
        excluded_lines=excluded,
        diagnostics=tuple(sorted(_dedupe(diags), key=diagnostic_sort_key)),
        reasons=checked_reasons(doc_reasons),
    )


def _dedupe(diags: Sequence[Diagnostic]) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    for d in diags:
        if d not in out:
            out.append(d)
    return out


def _add_reason(e: ExtractedEntry, code: str) -> ExtractedEntry:
    u = e.uncertainty
    return ExtractedEntry.model_validate(
        {
            **e.model_dump(),
            "uncertainty": Uncertainty(
                confidence=u.confidence,
                reasons=checked_reasons((*u.reasons, code)),
                alternatives=u.alternatives,
            ),
        }
    )
