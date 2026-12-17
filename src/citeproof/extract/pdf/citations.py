# Dashes of several kinds are the subject matter of this module.
# ruff: noqa: RUF001, RUF002
"""In-text citation finder: numeric with ranges, superscript (gated), author-year driven by the
parsed reference list, hyperref link merging rules.

The body text (every line outside the reference section, display maths skipped) is joined per
page with :func:`~citeproof.extract.pdf.joiner.join_lines`, so a citation broken across a line
is found whole. Each citation keeps its page, the printed page label and the boxes of the
words it covers (research note 08 section 2.8):

* **Numeric.** ``[n]``, ``[n, m]``, ``[n–m]``, optionally with a locator (``[3, p. 5]``).
  Ranges are expanded (``[1–4]`` gives 1, 2, 3, 4). A group is a citation only when every
  number lies in 1..N; a group that only fails by numbers above N (up to ``2N``) is reported
  as ``pdf.selfcheck.citation_out_of_range``.
* **Superscript.** ``^{n}`` groups from the line builder, used only when the document has
  fewer than three bracket citations (``superscript_gate``). A superscript must follow a word
  of at least two letters or a punctuation mark (not a digit or a single letter, which is
  mathematics), must not open a line (a footnote text) and every number must lie in 1..N.
  A single number ``n`` on a page that has a footnote ``n`` is a footnote mark: it is never a
  citation and is reported as ``pdf.selfcheck.superscript_ambiguous``. Accepted
  superscripts carry ``superscript_citation_gated``.
* **Printed numbers.** In a numbered list a number ``n`` cites the entry printed ``[n]``
  (or ``n.``), not the ``n``-th entry; a number that no entry carries stays unresolved
  (``citation_target_unresolved``, LOW).
* **Printed labels.** For lists with alphabetic labels (``[Knu84]``), a bracket group whose
  comma- or semicolon-separated items are all labels of the list.
* **Author-year.** Driven by the parsed reference list, not by a generic pattern: for every
  reference with first-author family ``S1`` and year ``Y`` the names accepted are
  ``S1 et al.`` (three or more authors, or a truncated list), the printed family names in
  order (``LeCun, Bengio & Hinton``, ``Wilkinson, Dumontier, Aalbersberg, Appleton et al.``),
  ``S1 and S2`` (two authors) or ``S1`` alone (one author), each followed by the year in any
  of the usual forms (``(2017)``, ``, 2017``, `` 2017``, ``[2017]``, ``2018a,b``). Matches
  within one pair of brackets form one citation. A span claimed by more than one reference
  resolves to all of them with ``author_year_citation_ambiguous``.
* **hyperref links.** Merged ``cite.*`` link annotations (:mod:`~citeproof.extract.pdf.anchors`)
  corroborate the text citations they overlap. A text citation whose links point to other
  references is reported as ``pdf.anchor_mismatch``; a link that overlaps no text citation
  becomes a citation of its own (via ``hyperref_link``), so a citation whose text could not
  be read is not lost.

Pages without a printed label carry ``page_label_unavailable``.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final, Literal

from pydantic import Field

from citeproof.core.diagnostics import diagnostic
from citeproof.core.refparse.authors import ParsedReference
from citeproof.core.refparse.reasons import checked_reasons
from citeproof.extract.pdf.anchors import CiteLink
from citeproof.extract.pdf.chars import Rect
from citeproof.extract.pdf.joiner import JoinedText, WordList, join_lines
from citeproof.extract.pdf.layout import CAPTION_RE, DocumentLayout, is_table_row
from citeproof.extract.pdf.lines import Line
from citeproof.model.base import CPModel
from citeproof.model.citation import CitationOccurrence
from citeproof.model.enums import CitationVia, Confidence
from citeproof.model.fields import Diagnostic, Uncertainty
from citeproof.model.location import PdfRegion, SourceLocation

__all__ = [
    "CITATION_DEFAULTS",
    "NUMERIC_CITE_RE",
    "BodyRun",
    "CitationConfig",
    "CitationKind",
    "CitationResult",
    "CitationTarget",
    "PdfCitation",
    "ReferenceInfo",
    "author_year_pattern",
    "body_runs",
    "equation_labels",
    "expand_numbers",
    "find_citations",
    "footnote_marks",
    "front_matter_end",
    "line_marks",
    "normalize_label",
]

_NUM: Final = r"\d{1,4}(?:\s*[-–—]\s*\d{1,4})?"
_LOCATOR: Final = (
    r"(?:\s*,\s*(?:p|pp|ch|chap|sec|Sect|Section|Chapter|Thm|Theorem|Fig|Eq|Table)\.?\s*[\w.–-]+)?"
)
#: A bracketed numeric citation group.
NUMERIC_CITE_RE: Final = re.compile(rf"\[\s*({_NUM}(?:\s*[,;]\s*{_NUM})*){_LOCATOR}\s*\]")
#: A parenthesised numeric group (Science/AAAS, ACS and many physics and medical styles).
PAREN_NUMERIC_RE: Final = re.compile(rf"\(\s*({_NUM}(?:\s*[,;]\s*{_NUM})*)\s*\)")
#: Words after which a parenthesised number is a cross-reference, not a citation.
_XREF_WORDS: Final = frozenset(
    {
        "algorithm", "appendix", "case", "chapter", "chap", "condition", "conditions", "constraint",
        "def", "definition", "eq", "eqs", "equation", "equations", "example", "fig", "figs", "figure",
        "figures", "item", "items", "lemma", "line", "lines", "panel", "panels", "problem", "prop",
        "proposition", "rule", "sec", "sect", "section", "sections", "stage", "step", "steps",
        "table", "tables", "theorem", "thm", "version",
    }
)  # fmt: skip
#: A mathematical relation right before a bracket group: an interval, not a citation.
_MATH_BEFORE_RE: Final = re.compile(r"[∈∉⊂⊆⊃⊇=≤≥<>×→↦]\s*$")
#: Words that announce an interval or a pair of values ("the interval [2, 4]").
_INTERVAL_WORDS_RE: Final = re.compile(
    r"\b(?:intervals?|ranges?|between|entries|values|coordinates|vectors?|tuples?|matrix|matrices|"
    r"pairs?|domain|bounds|segments?)\b[^.!?]*$",
    re.IGNORECASE,
)
#: A display-equation label at the end of a line: ``... = b (3)``.
_EQ_LABEL_RE: Final = re.compile(r"\((\d{1,3})\)\s*$")
#: IEEE-style compressed range of single-number groups: ``[3]-[6]``.
BRACKET_RANGE_RE: Final = re.compile(r"\[(\d{1,4})\]\s*[-–—]\s*\[(\d{1,4})\]")
_SUPERSCRIPT_RE: Final = re.compile(r"\^\{([^{}]*)\}")
_SUPERSCRIPT_NUMS_RE: Final = re.compile(rf"^\s*{_NUM}(?:\s*[,;]\s*{_NUM})*\s*$")
_RANGE_RE: Final = re.compile(r"^(\d+)\s*[-–—]\s*(\d+)$")
_FOOTNOTE_START_RE: Final = re.compile(r"^(?:\^\{(\d{1,2})\}|(\d{1,2})(?:\s|$))")
_ETAL: Final = r"et\s*al\.?"
_SEP: Final = r"(?:\s*,\s*(?:and\s+|&\s*)?|\s+and\s+|\s*&\s*)"
_PARTICLES: Final = r"(?:[\w'’-]+\s+){0,3}?"
_OPEN: Final = "(["
_CLOSE: Final = ")]"

CitationKind = Literal["numeric", "superscript", "label", "author_year", "link"]
_KIND_ORDER: Final[dict[str, int]] = {"numeric": 0, "superscript": 1, "label": 2, "author_year": 3, "link": 4}
_LABEL_GROUP_RE: Final = re.compile(r"\[([^\[\]]{1,200})\]")


@dataclass(frozen=True, slots=True)
class CitationConfig:
    """Citation-finder thresholds."""

    superscript_gate: int = 3
    #: Characters before a two-number bracket group searched for interval words.
    interval_window: int = 60
    max_range: int = 50
    footnote_zone_pct: int = 60
    footnote_size_margin: int = 50
    bracket_window: int = 300


CITATION_DEFAULTS: Final[CitationConfig] = CitationConfig()


class CitationTarget(CPModel):
    """One cited reference: the printed label, the entry ordinals it resolves to (several only
    when ambiguous) and the hyperref key when a link names it."""

    label: str
    entries: tuple[int, ...] = ()
    key: str | None = None


class PdfCitation(CPModel):
    """One printed citation (a bracket group, a superscript group, an author-year group, or a
    hyperref link without readable text)."""

    ordinal: int = Field(ge=1)
    kind: CitationKind
    via: CitationVia
    text: str
    targets: tuple[CitationTarget, ...]
    page: int = Field(ge=1)
    page_label: str | None = None
    regions: tuple[PdfRegion, ...] = ()
    context: str = "body"
    line_order: int = Field(ge=-1)
    offset: int = Field(ge=0)
    corroborated: bool = False
    uncertainty: Uncertainty = Uncertainty(confidence=Confidence.HIGH)

    @property
    def entries(self) -> tuple[int, ...]:
        """Every entry ordinal cited, one per target (the first candidate when ambiguous)."""
        return tuple(t.entries[0] for t in self.targets if t.entries)

    def to_occurrence(
        self, artifact_id: str, record_ids: Mapping[int, str], path: str | None = None
    ) -> CitationOccurrence:
        """The model :class:`CitationOccurrence` (``record_ids`` maps entry ordinals to record ids)."""
        resolved: list[str] = []
        for t in self.targets:
            for e in t.entries:
                rid = record_ids.get(e)
                if rid is not None and rid not in resolved:
                    resolved.append(rid)
        return CitationOccurrence(
            occurrence_id=f"{artifact_id[:16]}:c{self.ordinal}",
            via=self.via,
            keys=tuple(t.key for t in self.targets if t.key is not None),
            labels=tuple(t.label for t in self.targets),
            resolved_record_ids=tuple(resolved),
            context=self.context,
            location=SourceLocation(
                artifact_id=artifact_id,
                path=path,
                pdf_page=self.page,
                page_label=self.page_label,
                regions=self.regions,
            ),
            uncertainty=self.uncertainty,
        )


@dataclass(frozen=True, slots=True)
class ReferenceInfo:
    """What the author-year finder needs of one entry (1-based ``ordinal``)."""

    ordinal: int
    families: tuple[str, ...]
    truncated: bool
    year: str | None
    year_suffix: str | None
    key: str | None = None

    @staticmethod
    def from_parsed(ordinal: int, parsed: ParsedReference, key: str | None = None) -> ReferenceInfo:
        families: tuple[str, ...] = ()
        truncated = False
        if parsed.authors is not None and parsed.authors.persons:
            families = tuple(f for f in parsed.authors.families if f)
            truncated = parsed.authors.truncated
        year = parsed.value("year")
        if year is not None:
            m = re.search(r"\d{4}", year)
            year = m.group(0) if m else None
        return ReferenceInfo(ordinal, families, truncated, year, parsed.year_suffix, key)


@dataclass(frozen=True, slots=True)
class BodyRun:
    """The body lines of one page in reading order, joined into one text."""

    page: int
    lines: tuple[Line, ...]
    texts: tuple[str, ...]
    joined: JoinedText


@dataclass(frozen=True, slots=True)
class CitationResult:
    citations: tuple[PdfCitation, ...]
    diagnostics: tuple[Diagnostic, ...] = ()
    bracket_groups: int = 0
    superscript_enabled: bool = False


def expand_numbers(group: str, max_range: int = 50) -> list[int] | None:
    """Numbers of a numeric group (``"1–3, 5"`` -> 1, 2, 3, 5); ``None`` when malformed."""
    out: list[int] = []
    for part in re.split(r"\s*[,;]\s*", group.strip()):
        m = _RANGE_RE.match(part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if not 0 < b - a < max_range:
                return None
            out.extend(range(a, b + 1))
        elif part.isdigit():
            out.append(int(part))
        else:
            return None
    return out or None


def body_runs(lines: Sequence[Line], words: WordList) -> tuple[BodyRun, ...]:
    """Body lines grouped by page (reading order kept) and joined."""
    pages: dict[int, list[Line]] = {}
    order: list[int] = []
    for ln in lines:
        if ln.page not in pages:
            pages[ln.page] = []
            order.append(ln.page)
        pages[ln.page].append(ln)
    runs: list[BodyRun] = []
    for p in order:
        ls = tuple(pages[p])
        texts = tuple(ln.text for ln in ls)
        runs.append(BodyRun(p, ls, texts, join_lines(texts, words)))
    return tuple(runs)


def footnote_marks(
    lines: Sequence[Line], layout: DocumentLayout, body_size: int, cfg: CitationConfig
) -> set[tuple[int, int]]:
    """``(page, n)`` for footnote texts: small lines in the lower part of a page that open with n."""
    marks: set[tuple[int, int]] = set()
    for ln in lines:
        pl = layout.page(ln.page)
        if pl is None:
            continue
        m = _FOOTNOTE_START_RE.match(ln.text)
        if m is None:
            continue
        low = 100 * ln.top > cfg.footnote_zone_pct * pl.height
        small = ln.size < body_size - cfg.footnote_size_margin or ln.text.startswith("^{")
        if low and small:
            marks.add((ln.page, int(m.group(1) or m.group(2))))
    return marks


def _modal_size(lines: Sequence[Line]) -> int:
    counts: Counter[int] = Counter()
    for ln in lines:
        counts[ln.size] += ln.char_count
    return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0] if counts else 0


def _context(
    ln: Line, footnotes: set[tuple[int, int]], layout: DocumentLayout, body_size: int, cfg: CitationConfig
) -> str:
    t = ln.text.strip()
    if CAPTION_RE.match(t):
        return "caption"
    pl = layout.page(ln.page)
    if (
        pl is not None
        and 100 * ln.top > cfg.footnote_zone_pct * pl.height
        and ln.size < body_size - cfg.footnote_size_margin
        and any(p == ln.page for p, _ in footnotes)
    ):
        return "footnote"
    if is_table_row(t):
        return "table"
    return "body"


# -- locations ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Loc:
    line_order: int
    offset: int
    regions: tuple[PdfRegion, ...]
    lines: tuple[Line, ...]
    word_rects: tuple[Rect, ...] = ()


def _locate(run: BodyRun, start: int, end: int) -> _Loc:
    pieces = run.joined.source_spans(start, end)
    regions: list[PdfRegion] = []
    lines: list[Line] = []
    word_rects: list[Rect] = []
    for src, s, e in pieces:
        ln = run.lines[src]
        lines.append(ln)
        rect: Rect | None = None
        for w, (ws, we) in zip(ln.words, ln.word_spans, strict=True):
            if ws < e and s < we:
                word_rects.append(w.region)
                rect = w.region if rect is None else rect.union(w.region)
        if rect is not None:
            regions.append(PdfRegion(page=ln.page, bbox=rect.to_bbox()))
    if not lines:
        at = run.joined.source_at(start)
        ln = run.lines[at if at is not None else 0]
        return _Loc(ln.order, 0, (), (ln,))
    _, first_s, _ = pieces[0]
    return _Loc(lines[0].order, first_s, tuple(regions), tuple(lines), tuple(word_rects))


# -- numeric and superscript ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Found:
    kind: CitationKind
    run: int
    start: int
    end: int
    text: str
    targets: tuple[CitationTarget, ...]
    reasons: tuple[str, ...] = ()
    confidence: Confidence = Confidence.HIGH


def _numeric(
    runs: Sequence[BodyRun], n_refs: int, cfg: CitationConfig, diags: list[Diagnostic]
) -> tuple[list[_Found], int]:
    found: list[_Found] = []
    groups = 0
    for ri, run in enumerate(runs):
        text = run.joined.text
        taken: list[tuple[int, int]] = []
        for m in BRACKET_RANGE_RE.finditer(text):
            nums = expand_numbers(f"{m.group(1)}–{m.group(2)}", cfg.max_range)
            if nums and all(1 <= n <= n_refs for n in nums):
                groups += 1
                taken.append(m.span())
                targets = tuple(CitationTarget(label=str(n), entries=(n,)) for n in nums)
                found.append(_Found("numeric", ri, m.start(), m.end(), m.group(0), targets))
        for m in NUMERIC_CITE_RE.finditer(text):
            if any(a <= m.start() < b for a, b in taken):
                continue
            nums = expand_numbers(m.group(1), cfg.max_range)
            if not nums or len(set(nums)) != len(nums):
                # a citation group never lists a reference twice ("[1,1,2,2]" is table data)
                continue
            before = text[max(0, m.start() - cfg.interval_window) : m.start()]
            if _MATH_BEFORE_RE.search(before):
                continue  # "y ∈ [5, 6]": an interval
            if all(1 <= n <= n_refs for n in nums):
                groups += 1
                targets = tuple(CitationTarget(label=str(n), entries=(n,)) for n in nums)
                pair = len(nums) == 2 and not _RANGE_RE.match(m.group(1).strip())
                if pair and _INTERVAL_WORDS_RE.search(before):
                    found.append(
                        _Found(
                            "numeric",
                            ri,
                            m.start(),
                            m.end(),
                            m.group(0),
                            targets,
                            ("numeric_citation_ambiguous",),
                            Confidence.LOW,
                        )
                    )
                else:
                    found.append(_Found("numeric", ri, m.start(), m.end(), m.group(0), targets))
            elif n_refs and all(n >= 1 for n in nums) and max(nums) <= 2 * n_refs:
                for n in nums:
                    if n > n_refs:
                        diags.append(
                            diagnostic(
                                "pdf.selfcheck.citation_out_of_range",
                                {"number": str(n), "page": str(run.page), "count": str(n_refs)},
                            )
                        )
    return found, groups


def _by_printed_number(f: _Found, numbers: Mapping[int, int]) -> _Found:
    """``f`` with numeric targets resolved through the printed entry numbers.

    A number that no entry carries (two entries merged by the layout, a missing entry) is
    left unresolved, LOW, with ``citation_target_unresolved``: it is never moved onto a
    neighbouring entry.
    """
    if f.kind not in ("numeric", "superscript"):
        return f
    targets: list[CitationTarget] = []
    missing = False
    for t in f.targets:
        e = numbers.get(int(t.label)) if t.label.isdigit() else None
        if e is None:
            missing = True
            targets.append(CitationTarget(label=t.label))
        else:
            targets.append(CitationTarget(label=t.label, entries=(e,), key=t.key))
    if not missing:
        return replace(f, targets=tuple(targets))
    return replace(
        f,
        targets=tuple(targets),
        reasons=tuple(sorted({*f.reasons, "citation_target_unresolved"})),
        confidence=Confidence.LOW,
    )


def equation_labels(lines: Sequence[Line]) -> set[int]:
    """Numbers used as display-equation labels: ``(n)`` closing a maths line or a line with ``=``."""
    out: set[int] = set()
    for ln in lines:
        m = _EQ_LABEL_RE.search(ln.text)
        if m is not None and (ln.math or "=" in ln.text[: m.start()]):
            out.add(int(m.group(1)))
    return out


def _paren_numeric(
    runs: Sequence[BodyRun], n_refs: int, eq_labels: set[int], cfg: CitationConfig
) -> tuple[list[_Found], int]:
    """Parenthesised numeric groups ``(9, 13)``, ``(26)``, ``(1-3)`` (numbered lists only)."""
    found: list[_Found] = []
    for ri, run in enumerate(runs):
        text = run.joined.text
        for m in PAREN_NUMERIC_RE.finditer(text):
            nums = expand_numbers(m.group(1), cfg.max_range)
            if not nums or len(set(nums)) != len(nums) or not all(1 <= n <= n_refs for n in nums):
                continue
            before = text[: m.start()]
            if before[-1:].isalnum() or before[-1:] in ("_", "^", "'"):
                continue  # f(1), x_(2): mathematics
            word = re.search(r"([A-Za-z]+)\.?\s*$", before)
            if word is not None and word.group(1).lower() in _XREF_WORDS:
                continue  # "Eq. (3)", "Table (2)"
            if _MATH_BEFORE_RE.search(before[-cfg.interval_window :]):
                continue
            if len(nums) == 1 and nums[0] in eq_labels:
                continue  # also a display-equation label
            src = run.joined.source_at(m.start())
            if src is not None and run.lines[src].math:
                continue
            targets = tuple(CitationTarget(label=str(n), entries=(n,)) for n in nums)
            found.append(
                _Found(
                    "numeric",
                    ri,
                    m.start(),
                    m.end(),
                    m.group(0),
                    targets,
                    ("numeric_parenthesis_citation",),
                    Confidence.MEDIUM,
                )
            )
    return found, len(found)


def _superscript_allowed(before: str) -> bool:
    """A superscript citation follows a word of two or more letters or a punctuation mark."""
    if not before:
        return False
    if before[-1].isspace():
        return False
    if before[-1] in ".,;:!?)]’'\"”":
        return True
    m = re.search(r"(\w+)$", before)
    if m is None:
        return False
    word = m.group(1)
    return len(word) >= 2 and word[-1].isalpha() and not any(c.isdigit() for c in word)


_CAP_WORD_BEFORE_RE: Final = re.compile(r"[A-Z][\w'’.-]*[,]?\s*$")
_ABSTRACT_RE: Final = re.compile(r"^\s*(?:abstract|summary)\b", re.IGNORECASE)
_LINE_MARK_RE: Final = re.compile(r"^\^\{(\d{1,2})\}\s*\S")


def front_matter_end(lines: Sequence[Line]) -> tuple[int, int] | None:
    """``(page, order)`` of the abstract heading on the first page: lines before it are the
    title and author block (affiliation marks, not citations)."""
    if not lines:
        return None
    first = min(ln.page for ln in lines)
    for ln in lines:
        if ln.page == first and _ABSTRACT_RE.match(ln.text):
            return first, ln.order
    return None


def line_marks(lines: Sequence[Line]) -> set[tuple[int, int]]:
    """``(page, n)`` for lines that open with a superscript ``n`` (affiliation or footnote texts)."""
    out: set[tuple[int, int]] = set()
    for ln in lines:
        m = _LINE_MARK_RE.match(ln.text)
        if m is not None:
            out.add((ln.page, int(m.group(1))))
    return out


def _superscripts(
    runs: Sequence[BodyRun],
    n_refs: int,
    footnotes: set[tuple[int, int]],
    diags: list[Diagnostic],
    front: tuple[int, int] | None = None,
    marks: set[tuple[int, int]] | None = None,
) -> list[_Found]:
    found: list[_Found] = []
    marks = marks or set()
    for ri, run in enumerate(runs):
        text = run.joined.text
        candidates: list[tuple[re.Match[str], int | None]] = []
        name_marks: Counter[int] = Counter()
        for m in _SUPERSCRIPT_RE.finditer(text):
            src = run.joined.source_at(m.start())
            candidates.append((m, src))
            if src is not None and _CAP_WORD_BEFORE_RE.search(text[max(0, m.start() - 40) : m.start()]):
                name_marks[src] += 1
        for m, src in candidates:
            content = m.group(1)
            if not _SUPERSCRIPT_NUMS_RE.match(content):
                continue
            if src is not None:
                ln = run.lines[src]
                spans = run.joined.source_spans(m.start(), m.end())
                if ln.math or (spans and spans[0][1] == 0):
                    continue  # display maths, or a footnote text opening its line
                if front is not None and ln.page == front[0] and ln.order < front[1]:
                    continue  # the title and author block
                if name_marks[src] >= 2:
                    continue  # an author line: "David Silver,^1 Thomas Hubert,^1 ..."
            if not _superscript_allowed(text[: m.start()]):
                continue
            nums = expand_numbers(content)
            if not nums or not all(1 <= n <= n_refs for n in nums):
                continue
            if len(nums) == 1 and ((run.page, nums[0]) in footnotes or (run.page, nums[0]) in marks):
                diags.append(
                    diagnostic(
                        "pdf.selfcheck.superscript_ambiguous", {"number": str(nums[0]), "page": str(run.page)}
                    )
                )
                continue
            targets = tuple(CitationTarget(label=str(n), entries=(n,)) for n in nums)
            found.append(
                _Found(
                    "superscript",
                    ri,
                    m.start(),
                    m.end(),
                    m.group(0),
                    targets,
                    ("superscript_citation_gated",),
                    Confidence.MEDIUM,
                )
            )
    return found


# -- printed labels ([Knu84]) -----------------------------------------------------------------------


_PLUS_RE: Final = re.compile(r"\s*(?:\^\{\+\}|\+)\s*")


def normalize_label(label: str) -> str:
    """A printed label for matching: ``WPN + 19`` and ``WPN^{+}19`` read ``WPN+19``."""
    return _PLUS_RE.sub("+", label.strip())


def _labels(runs: Sequence[BodyRun], labels: Mapping[str, int]) -> list[_Found]:
    """Bracket groups whose comma- or semicolon-separated items are all printed entry labels."""
    norm = {normalize_label(k): v for k, v in labels.items()}
    found: list[_Found] = []
    for ri, run in enumerate(runs):
        for m in _LABEL_GROUP_RE.finditer(run.joined.text):
            items = [normalize_label(x) for x in re.split(r"[,;]", m.group(1))]
            if not items or any(x not in norm for x in items):
                continue
            targets = tuple(CitationTarget(label=x, entries=(norm[x],)) for x in items)
            found.append(_Found("label", ri, m.start(), m.end(), m.group(0), targets))
    return found


# -- author-year ------------------------------------------------------------------------------------


#: Further years after an author-year match: ", 2026", "; 2019b", ", n.d.".
_YEAR_TAIL_RE: Final[re.Pattern[str]] = re.compile(r"(?:\s*[,;]\s*(?:\d{4}[a-z]?|n\.\s*d\.))+")


def _name(family: str) -> str:
    parts = [re.escape(p) for p in unicodedata.normalize("NFC", family).split()]
    return r"(?<!\w)" + r"\s+".join(parts) + r"(?!\w)"


def author_year_pattern(ref: ReferenceInfo) -> re.Pattern[str] | None:
    """The citation pattern of one reference, or ``None`` without a first author and a year."""
    if not ref.families or ref.year is None:
        return None
    fam = ref.families
    n = len(fam)
    s1 = _name(fam[0])
    alts: list[str] = []
    if n >= 3 or ref.truncated:
        alts.append(rf"{s1}\s*,?\s+{_ETAL}")
    for k in range(min(n, 8), 1, -1):
        seq = s1 + "".join(rf"{_SEP}{_PARTICLES}{_name(f)}" for f in fam[1:k])
        if k < n or ref.truncated:
            alts.append(rf"{seq}\s*,?\s+{_ETAL}")
        else:
            alts.append(seq)
    if n == 1 and not ref.truncated:
        alts.append(rf"{s1}(?!\s*,?\s*(?:{_ETAL}|and\s|&))")
    who = "(?:" + "|".join(alts) + ")"
    y = re.escape(ref.year)
    suf = ref.year_suffix
    if suf:
        year = rf"{y}(?:{re.escape(suf)}|[a-z]?(?:\s*,\s*[a-z])*?\s*,\s*{re.escape(suf)})(?![a-z\d])"
    else:
        year = rf"{y}(?![a-z\d])"
    lead = r",?\s*[\(\[]?\s*(?:(?:\d{4}[a-z]?|n\.\s*d\.)\s*[,;]\s*)*"
    return re.compile(who + lead + year)


def _label(text: str) -> str:
    """A printed author-year label without brackets: ``Vaswani et al. (2017`` -> ``Vaswani et al. 2017``."""
    return re.sub(r"\s+", " ", re.sub(r"[()\[\]]", " ", text)).strip(" ,;")


def _enclosure(text: str, start: int, end: int, window: int) -> tuple[int, int] | None:
    """The innermost ``(...)``/``[...]`` around ``text[start:end]`` within ``window``."""
    depth = 0
    i = start - 1
    lo = max(0, start - window)
    open_at: int | None = None
    while i >= lo:
        c = text[i]
        if c in _CLOSE:
            depth += 1
        elif c in _OPEN:
            if depth == 0:
                open_at = i
                break
            depth -= 1
        i -= 1
    if open_at is None:
        return None
    depth = 0
    j = end
    hi = min(len(text), end + window)
    while j < hi:
        c = text[j]
        if c in _OPEN:
            depth += 1
        elif c in _CLOSE:
            if depth == 0:
                return (open_at, j + 1)
            depth -= 1
        j += 1
    return None


def _author_year(runs: Sequence[BodyRun], refs: Sequence[ReferenceInfo], cfg: CitationConfig) -> list[_Found]:
    matches: dict[tuple[int, int, int], list[int]] = {}
    for ref in refs:
        rx = author_year_pattern(ref)
        if rx is None:
            continue
        for ri, run in enumerate(runs):
            for m in rx.finditer(run.joined.text):
                matches.setdefault((ri, m.start(), m.end()), []).append(ref.ordinal)
    # A match contained in a longer match of another reference is part of that citation. When
    # the longer match only adds further years of the same authors ("Chen et al., 2025, 2026"),
    # the shorter match is one more target of that citation; otherwise it is dropped.
    spans = sorted(matches)
    kept: list[tuple[int, int, int]] = []
    extra: dict[tuple[int, int, int], list[tuple[int, int, int]]] = {}
    for sp in spans:
        outer = [o for o in spans if o != sp and o[0] == sp[0] and o[1] <= sp[1] and sp[2] <= o[2]]
        if not outer:
            kept.append(sp)
            continue
        text = runs[sp[0]].joined.text
        for o in outer:
            if o[1] == sp[1] and _YEAR_TAIL_RE.fullmatch(text, sp[2], o[2]):
                extra.setdefault(o, []).append(sp)
    singles: list[tuple[int, int, int, tuple[CitationTarget, ...], tuple[str, ...], Confidence]] = []
    for ri, s, e in kept:
        group: list[CitationTarget] = []
        reasons: tuple[str, ...] = ()
        conf = Confidence.HIGH
        for sp in [*sorted(extra.get((ri, s, e), []), key=lambda x: x[2]), (ri, s, e)]:
            cands = tuple(sorted(set(matches[sp])))
            label = _label(runs[ri].joined.text[sp[1] : sp[2]])
            group.append(CitationTarget(label=label, entries=cands))
            if len(cands) > 1:
                reasons = ("author_year_citation_ambiguous",)
                conf = Confidence.LOW
        singles.append((ri, s, e, tuple(group), reasons, conf))
    # Group matches that share one pair of brackets.
    found: list[_Found] = []
    group_of: dict[tuple[int, int, int], int] = {}
    spans_of: dict[int, list[tuple[int, int]]] = {}
    for ri, s, e, targets, reasons, conf in singles:
        text = runs[ri].joined.text
        enc = _enclosure(text, s, e, cfg.bracket_window)
        gkey = (ri, enc[0], enc[1]) if enc is not None else None
        if gkey is not None and gkey in group_of:
            idx = group_of[gkey]
            spans_of[idx].append((s, e))
            prev = found[idx]
            lowest = prev.confidence if prev.confidence.rank <= conf.rank else conf
            found[idx] = _Found(
                "author_year",
                ri,
                prev.start,
                gkey[2],
                text[prev.start : gkey[2]].strip(),
                (*prev.targets, *targets),
                checked_reasons((*prev.reasons, *reasons)),
                lowest,
            )
            continue
        spans_of[len(found)] = [(s, e)]
        if gkey is not None:
            group_of[gkey] = len(found)
            start, end = gkey[1], gkey[2]
            if s < start:
                start = s
            if e > end:
                end = e
        else:
            start, end = s, e
            # narrative form "Name (2017)": include the closing bracket
            if text[s:e].rstrip()[-1:].isdigit() or text[s:e][-1:].isalpha():
                tail = text[e : e + 1]
                if tail in _CLOSE and any(c in _OPEN for c in text[s:e]):
                    end = e + 1
        found.append(_Found("author_year", ri, start, end, text[start:end].strip(), targets, reasons, conf))
    # Items of a bracket group that match no entry are kept as unresolved targets.
    for (ri, a, b), idx in group_of.items():
        text = runs[ri].joined.text
        missing = [
            CitationTarget(label=_label(text[i:j]), entries=())
            for i, j in _group_items(text, a + 1, b - 1)
            if _GENERIC_ITEM_RE.match(text[i:j]) and not any(i < e and s < j for s, e in spans_of[idx])
        ]
        if missing:
            f = found[idx]
            found[idx] = _Found(
                f.kind,
                f.run,
                f.start,
                f.end,
                f.text,
                (*f.targets, *missing),
                checked_reasons((*f.reasons, "citation_target_unresolved")),
                Confidence.LOW,
            )
    return found


_NOT_NAMES: Final = frozenset(
    {
        "january", "february", "march", "april", "may", "june", "july", "august", "september",
        "october", "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
        "sept", "oct", "nov", "dec", "spring", "summer", "autumn", "fall", "winter", "table",
        "tables", "figure", "figures", "fig", "section", "sections", "chapter", "appendix", "eq",
        "equation", "in", "the", "see", "since", "until", "from", "before", "after", "during",
        "year", "years", "version", "release", "edition", "vol", "volume", "accessed", "retrieved",
        "updated", "published", "copyright", "note", "as", "of", "by", "for", "and", "or", "also",
    }
)  # fmt: skip
_NAME_PART: Final = r"[A-Z][\w'’\-]+"
#: One generic author-year item: "Maas et al., 2011", "Polyak & Juditsky, 1992", "e.g. Hinton et al. 2012b".
_GENERIC_ITEM_RE: Final = re.compile(
    r"^\s*(?:(?:e\.\s?g\.|i\.\s?e\.|see|cf\.)[,:]?\s+)?"
    rf"(?P<who>{_NAME_PART}(?:\s+(?:van|von|der|den|de|di|da|du|le|la|del|dos)\s+{_NAME_PART}|\s+{_NAME_PART})*"
    rf"(?:\s*,?\s+{_ETAL}|\s*(?:,\s*|\s+and\s+|\s*&\s*){_NAME_PART}(?:\s+{_NAME_PART})*)*)"
    r"\s*,?\s+(?:1[5-9]|20)\d\d[a-z]?(?:\s*,\s*(?:(?:1[5-9]|20)\d\d)?[a-z])*\s*$"
)
#: A narrative citation "Roux & Fitzgibbon (2010)", "Kingma and Welling (2013)", "Maas et al. (2011)"
#: (a single name before a year in brackets is too often something else to count on its own).
_NARRATIVE_RE: Final = re.compile(
    rf"(?<![\w-])(?P<who>{_NAME_PART}(?:\s+{_ETAL}|\s*(?:and|&)\s*{_NAME_PART}))\s*"
    r"\((?:1[5-9]|20)\d\d[a-z]?\)"
)
_PAREN_GROUP_RE: Final = re.compile(r"\(([^()]{4,300})\)")


def _plausible_names(item: str) -> bool:
    m = _GENERIC_ITEM_RE.match(item) or _NARRATIVE_RE.search(item)
    if m is None:
        return False
    first = re.match(r"[A-Z][\w'’\-]+", m.group("who"))
    if first is None:
        return False
    tok = first.group(0)
    return tok.lower() not in _NOT_NAMES and not tok.isupper() and not any(c.isdigit() for c in tok)


def _group_items(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """``[start, end)`` spans of the ``;``-separated items of a bracket group, stripped."""
    out: list[tuple[int, int]] = []
    i = start
    for j in [*(k for k in range(start, end) if text[k] == ";"), end]:
        a, b = i, j
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        if b > a:
            out.append((a, b))
        i = j + 1
    return out


def _unresolved_author_year(runs: Sequence[BodyRun], taken: Sequence[tuple[int, int, int]]) -> list[_Found]:
    """Author-year citations of the text that match no entry at all, as unresolved citations
    (a reference the list parse missed must not vanish without a trace)."""
    found: list[_Found] = []
    for ri, run in enumerate(runs):
        text = run.joined.text
        claimed = [(s, e) for r, s, e in taken if r == ri]
        for m in _PAREN_GROUP_RE.finditer(text):
            if any(s < m.end() and m.start() < e for s, e in claimed):
                continue
            items = [
                (i, j)
                for i, j in _group_items(text, m.start(1), m.end(1))
                if _GENERIC_ITEM_RE.match(text[i:j]) and _plausible_names(text[i:j])
            ]
            if not items:
                continue
            claimed.append(m.span())
            targets = tuple(CitationTarget(label=_label(text[i:j]), entries=()) for i, j in items)
            found.append(
                _Found(
                    "author_year",
                    ri,
                    m.start(),
                    m.end(),
                    m.group(0),
                    targets,
                    ("citation_target_unresolved",),
                    Confidence.LOW,
                )
            )
        for m in _NARRATIVE_RE.finditer(text):
            if any(s < m.end() and m.start() < e for s, e in claimed) or not _plausible_names(m.group(0)):
                continue
            claimed.append(m.span())
            found.append(
                _Found(
                    "author_year",
                    ri,
                    m.start(),
                    m.end(),
                    m.group(0),
                    (CitationTarget(label=_label(m.group(0)), entries=()),),
                    ("citation_target_unresolved",),
                    Confidence.LOW,
                )
            )
    return found


# -- assembly ------------------------------------------------------------------------------------


def _word_in_link(w: Rect, link: Rect) -> bool:
    """The word overlaps the link horizontally and its vertical centre lies inside the link."""
    cy2 = w.top + w.bottom
    return w.x0 < link.x1 and link.x0 < w.x1 and 2 * link.top <= cy2 <= 2 * link.bottom


def find_citations(
    body_lines: Sequence[Line],
    layout: DocumentLayout,
    words: WordList,
    *,
    n_refs: int,
    family: Literal["numeric", "author-year", "unknown"],
    references: Sequence[ReferenceInfo] = (),
    labels: Mapping[str, int] | None = None,
    links: Sequence[CiteLink] = (),
    key_to_entry: Mapping[str, int] | None = None,
    numbers: Mapping[int, int] | None = None,
    cfg: CitationConfig = CITATION_DEFAULTS,
) -> CitationResult:
    """Find the in-text citations of ``body_lines`` (see the module docstring).

    ``numbers`` maps the printed number of each entry of a numbered list to its ordinal. When
    given, a numeric or superscript citation ``n`` resolves to the entry printed ``[n]``, not
    to the ``n``-th entry, and a number that no entry carries is left unresolved.
    """
    lines = [ln for ln in body_lines if not ln.math]
    runs = body_runs(lines, words)
    diags: list[Diagnostic] = []
    body_size = _modal_size(lines)
    # Footnotes may sit inside the reference section's line range (a footnote on the page where
    # the list starts), so every line of the document is searched for footnote texts.
    footnotes = footnote_marks(layout.lines, layout, body_size, cfg)
    found: list[_Found] = []
    groups = 0
    sup_enabled = False
    if family != "author-year" and n_refs > 0:
        numeric, groups = _numeric(runs, n_refs, cfg, diags)
        found.extend(numeric)
        if family == "numeric" and groups < cfg.superscript_gate:
            # Science/AAAS, ACS and similar styles cite in parentheses: "(9, 13)".
            paren, n_paren = _paren_numeric(runs, n_refs, equation_labels(body_lines), cfg)
            if n_paren >= cfg.superscript_gate:
                taken = [(f.run, f.start, f.end) for f in found]
                found.extend(
                    f for f in paren if not any(r == f.run and s < f.end and f.start < e for r, s, e in taken)
                )
                groups += n_paren
        if family == "numeric" and groups < cfg.superscript_gate:
            sup_enabled = True
            found.extend(
                _superscripts(
                    runs,
                    n_refs,
                    footnotes,
                    diags,
                    front=front_matter_end(lines),
                    marks=line_marks(layout.lines),
                )
            )
    if labels:
        found.extend(_labels(runs, labels))
    if family != "numeric" and references:
        taken = [(f.run, f.start, f.end) for f in found]
        found.extend(
            f
            for f in _author_year(runs, references, cfg)
            if not any(r == f.run and s < f.end and f.start < e for r, s, e in taken)
        )
        if family == "author-year":
            found.extend(_unresolved_author_year(runs, [(f.run, f.start, f.end) for f in found]))

    if numbers is not None:
        found = [_by_printed_number(f, numbers) for f in found]
    keys = dict(key_to_entry or {})
    entry_keys = {e: k for k, e in keys.items()}
    link_used = [False] * len(links)
    built: list[tuple[tuple[int, int, int, int], dict[str, object]]] = []
    for f in found:
        run = runs[f.run]
        loc = _locate(run, f.start, f.end)
        ln0 = loc.lines[0]
        context = _context(ln0, footnotes, layout, body_size, cfg)
        reasons = list(f.reasons)
        label = _page_label(layout, run.page)
        if label is None:
            reasons.append("page_label_unavailable")
        targets = [
            CitationTarget(label=t.label, entries=t.entries, key=entry_keys.get(t.entries[0]))
            if len(t.entries) == 1
            else t
            for t in f.targets
        ]
        corroborated = False
        confidence = f.confidence
        hits = [
            i
            for i, lk in enumerate(links)
            if lk.page == run.page
            and any(_word_in_link(w, rect) for w in loc.word_rects for rect in lk.rects)
        ]
        if hits:
            linked = {keys[links[i].key] for i in hits if links[i].key in keys}
            cited = {e for t in targets for e in t.entries}
            for i in hits:
                link_used[i] = True
            open_targets = [k for k, t in enumerate(targets) if not t.entries]
            spare = sorted(linked - cited)
            if open_targets and spare and len(spare) in (1, len(open_targets)):
                # the link names the entry an unresolved item could not be matched to
                for n, k in enumerate(open_targets):
                    e = spare[n] if len(spare) == len(open_targets) else spare[0]
                    targets[k] = CitationTarget(label=targets[k].label, entries=(e,), key=entry_keys.get(e))
                cited = {e for t in targets for e in t.entries}
                if all(t.entries for t in targets) and "citation_target_unresolved" in reasons:
                    reasons = [r for r in reasons if r != "citation_target_unresolved"]
                    if not set(reasons) - {"page_label_unavailable"}:
                        confidence = Confidence.HIGH  # every item named by its link
            if linked and linked <= cited:
                corroborated = True
                if confidence is Confidence.MEDIUM and f.kind == "superscript":
                    confidence = Confidence.HIGH
            elif linked:
                diags.append(
                    diagnostic(
                        "pdf.anchor_mismatch",
                        {"detail": f"citation {f.text!r} on page {run.page} links to other references"},
                    )
                )
        unc = Uncertainty(confidence=confidence, reasons=checked_reasons(reasons))
        cit: dict[str, object] = dict(
            kind=f.kind,
            via=CitationVia.PDF_TEXT,
            text=f.text,
            targets=tuple(targets),
            page=run.page,
            page_label=label,
            regions=loc.regions,
            context=context,
            line_order=loc.line_order,
            offset=loc.offset,
            corroborated=corroborated,
            uncertainty=unc,
        )
        built.append(((loc.line_order, loc.offset, _KIND_ORDER[f.kind], f.start), cit))

    by_order: dict[int, Line] = {ln.order: ln for ln in layout.lines}
    for i, lk in enumerate(links):
        if link_used[i] or lk.key not in keys:
            continue
        orders = [o for o in lk.line_orders if o >= 0]
        first = min(orders) if orders else -1
        texts: list[str] = []
        offset: int | None = None
        for o in sorted(set(orders)):
            ln = by_order[o]
            for w, (ws, _) in zip(ln.words, ln.word_spans, strict=True):
                if any(_word_in_link(w.region, r) for r in lk.rects):
                    texts.append(w.text)
                    if offset is None and o == first:
                        offset = ws
        label = _page_label(layout, lk.page)
        reasons = [] if label is not None else ["page_label_unavailable"]
        cit = dict(
            kind="link",
            via=CitationVia.HYPERREF_LINK,
            text=" ".join(texts),
            targets=(CitationTarget(label=" ".join(texts), entries=(keys[lk.key],), key=lk.key),),
            page=lk.page,
            page_label=label,
            regions=tuple(PdfRegion(page=lk.page, bbox=r.to_bbox()) for r in lk.rects),
            context="body",
            line_order=first,
            offset=offset or 0,
            corroborated=True,
            uncertainty=Uncertainty(confidence=Confidence.HIGH, reasons=checked_reasons(reasons)),
        )
        built.append(((first, offset or 0, _KIND_ORDER["link"], lk.annotation_indexes[0]), cit))

    built.sort(key=lambda kv: kv[0])
    out = tuple(PdfCitation.model_validate({**c, "ordinal": k}) for k, (_, c) in enumerate(built, 1))
    return CitationResult(out, tuple(diags), groups, sup_enabled)


def _page_label(layout: DocumentLayout, page: int) -> str | None:
    pl = layout.page(page)
    return pl.label if pl is not None else None
