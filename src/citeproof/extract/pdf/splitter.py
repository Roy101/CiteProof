"""Entry splitting: sequential [n]/n. markers, hanging indent, or hyperref cite.* anchor positions;
reports split confidence.

The reference lines of a :class:`~citeproof.extract.pdf.sections.ReferenceSection` are cut into
entries (research note 08 section 2.6):

1. **Numbered markers.** For ``[n]`` and ``n.`` the number of markers that continue the
   sequence 1, 2, 3, ... (skipping ahead by at most ``max_gap``) is counted (a plain count is
   not enough: a continuation line such as ``2018. Contextual ...`` starts with ``n.``). With
   at least three in sequence (or every marker, for lists shorter than three) the list is
   numbered, and a line starts a new entry
   only when its marker is the expected next number. A marker that skips ahead by at most
   ``max_gap`` numbers also starts an entry when the line sits left of the continuation
   indent; the entry and the list then carry ``numbering_gap``.
2. **Printed labels.** Otherwise, when at least three lines open with an alphabetic label
   (``[Knu84]``, ``[ADG+16]``, amsalpha/alpha styles) and the labels are in alphabetical
   order (at least 80 % of consecutive pairs), a line opening with a label starts an entry.
3. **Hanging indent.** Otherwise, per (page, column) the left margin is the smallest line
   start, and a line within ``indent_tolerance`` (1.5 pt) of it starts an entry. A column
   piece whose lines all share one start position is either a run of one-line entries or
   the continuation of an entry from the previous column; it is a continuation when its
   start equals the margin of another piece of the same column plus the document's
   hanging indent, or when its first line starts with a lower-case letter or a digit.
   Entries carry ``entry_split_by_indent``.
4. **Spacing.** When no line of the list is indented, entries are separated by vertical
   gaps larger than the smallest line pitch by ``gap_tolerance`` (1 pt) and carry
   ``entry_split_by_spacing``. Without gaps every line is an entry. The first line of a new
   column or page starts an entry only when the list's gap-separated entries share an
   author-date opening (``Family, Given. 2001.``; ``opening_pct``, 90 %), the lines from it
   to the next gap open the same way and the entry before it already holds its whole
   opening; otherwise it continues the entry before it.
5. **hyperref anchors.** When every ``cite.*`` destination marks a distinct reference line and
   the first reference line is marked, the anchors are an independent split. If it agrees
   with the text split, the text split stands and is corroborated (indent and spacing
   reasons are dropped). If it disagrees, the anchor split is used, every entry carries
   ``split_by_hyperref_anchor`` and ``pdf.anchor_mismatch`` is reported.

Lines before the first entry start are never dropped: they become an entry of their own
with ``orphan_lines`` (and are also listed as ``orphans``).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from itertools import pairwise
from typing import Final

from citeproof.core.diagnostics import diagnostic
from citeproof.core.refparse.reasons import checked_reasons
from citeproof.extract.pdf.anchors import AnchorTarget
from citeproof.extract.pdf.lines import Line
from citeproof.model.fields import Diagnostic

__all__ = [
    "BRACKET_MARKER_RE",
    "DOT_MARKER_RE",
    "SPLIT_DEFAULTS",
    "EntryLines",
    "SplitConfig",
    "SplitMode",
    "SplitResult",
    "sequence_hits",
    "split_entries",
]

BRACKET_MARKER_RE: Final = re.compile(r"^\[(\d{1,4})\]")
#: An alphabetic printed label opening a line: ``[Knu84]``, ``[ADG+16]``, ``[WPN + 19]`` (the
#: ``+`` may be a superscript, written ``^{+}`` by the line builder).
ALPHA_MARKER_RE: Final = re.compile(r"^\[([A-Za-z][\w'\-]{0,10}(?:\s?\+\s?|\^\{\+\})?\w{0,4})\]")
DOT_MARKER_RE: Final = re.compile(r"^(\d{1,4})\.(?=\s|$)")


@dataclass(frozen=True, slots=True)
class SplitConfig:
    """Splitting thresholds (centipoints)."""

    indent_tolerance: int = 150
    min_sequence: int = 3
    max_gap: int = 5
    gap_tolerance: int = 100
    #: Alphabetic labels: share (percent) of consecutive label pairs in alphabetical order.
    alpha_order_pct: int = 80
    #: Spacing: share (percent) of gap-separated entries that must open with the list's
    #: opening signature before a line at the top of a column or page may start an entry.
    opening_pct: int = 90


SPLIT_DEFAULTS: Final[SplitConfig] = SplitConfig()


class SplitMode(StrEnum):
    NUMBERED_BRACKET = "numbered_bracket"
    NUMBERED_DOT = "numbered_dot"
    ALPHA_LABEL = "alpha_label"
    HANGING_INDENT = "hanging_indent"
    SPACING = "spacing"
    HYPERREF_ANCHOR = "hyperref_anchor"


@dataclass(frozen=True, slots=True)
class EntryLines:
    """The lines of one entry. ``number`` is the printed marker number (numbered lists)."""

    lines: tuple[Line, ...]
    number: int | None = None
    key: str | None = None
    anchor_name: str | None = None
    reasons: tuple[str, ...] = ()

    @property
    def first(self) -> Line:
        return self.lines[0]


@dataclass(frozen=True, slots=True)
class SplitResult:
    mode: SplitMode
    entries: tuple[EntryLines, ...]
    orphans: tuple[Line, ...] = ()
    anchors_used: bool = False
    anchors_agree: bool | None = None
    diagnostics: tuple[Diagnostic, ...] = ()


def sequence_hits(texts: Sequence[str], rx: re.Pattern[str], max_gap: int = 0) -> int:
    """How many markers continue the sequence 1, 2, 3, ... in ``texts``.

    With ``max_gap`` a marker may also skip ahead by up to that many numbers (a list with a
    missing number still counts as numbered).
    """
    hits = 0
    expect = 1
    for t in texts:
        m = rx.match(t)
        if m is None:
            continue
        n = int(m.group(1))
        if n == expect or (hits and expect < n <= expect + max_gap):
            hits += 1
            expect = n + 1
    return hits


def _group_key(ln: Line) -> tuple[int, int]:
    return (ln.page, ln.column)


def _continuation_x(lines: Sequence[Line], rx: re.Pattern[str]) -> dict[tuple[int, int], int]:
    """Most common start of the non-marker lines per (page, column)."""
    counts: dict[tuple[int, int], Counter[int]] = {}
    for ln in lines:
        if not rx.match(ln.text):
            counts.setdefault(_group_key(ln), Counter())[ln.x0] += 1
    return {k: max(c.items(), key=lambda kv: (kv[1], -kv[0]))[0] for k, c in counts.items()}


def _split_numbered(
    lines: Sequence[Line], rx: re.Pattern[str], cfg: SplitConfig
) -> tuple[list[EntryLines], list[Line]]:
    cont = _continuation_x(lines, rx)
    entries: list[list[Line]] = []
    numbers: list[int] = []
    gaps: list[bool] = []
    orphans: list[Line] = []
    expect: int | None = None
    for ln in lines:
        m = rx.match(ln.text)
        start = False
        gap = False
        if m:
            n = int(m.group(1))
            if expect is None:
                start, gap = True, n != 1
            elif n == expect:
                start = True
            elif expect < n <= expect + cfg.max_gap:
                cx = cont.get(_group_key(ln))
                if cx is None or ln.x0 < cx - cfg.indent_tolerance:
                    start = gap = True
        if start and m:
            entries.append([ln])
            numbers.append(int(m.group(1)))
            gaps.append(gap)
            expect = int(m.group(1)) + 1
        elif entries:
            entries[-1].append(ln)
        else:
            orphans.append(ln)
    out = [
        EntryLines(tuple(e), number=n, reasons=("numbering_gap",) if g else ())
        for e, n, g in zip(entries, numbers, gaps, strict=True)
    ]
    return out, orphans


def _alpha_labels(lines: Sequence[Line], cfg: SplitConfig) -> tuple[list[EntryLines], list[Line]] | None:
    """Split at lines opening with an alphabetic label, when the labels look like a sorted list."""
    labels = [m.group(1) for ln in lines if (m := ALPHA_MARKER_RE.match(ln.text)) is not None]
    if len(labels) < cfg.min_sequence:
        return None
    if not any(c.isdigit() for lab in labels for c in lab):
        return None  # "[Online]", "[Accessed]": not labels
    keys = [re.sub(r"[^a-z0-9]", "", lab.lower()) for lab in labels]
    ordered = sum(1 for a, b in pairwise(keys) if a[:3] <= b[:3])
    if 100 * ordered < cfg.alpha_order_pct * (len(keys) - 1):
        return None
    entries: list[list[Line]] = []
    orphans: list[Line] = []
    for ln in lines:
        if ALPHA_MARKER_RE.match(ln.text):
            entries.append([ln])
        elif entries:
            entries[-1].append(ln)
        else:
            orphans.append(ln)
    return [EntryLines(tuple(e)) for e in entries], orphans


def _hanging_indent(lines: Sequence[Line], cfg: SplitConfig) -> tuple[list[EntryLines], list[Line]] | None:
    """Split by hanging indent; ``None`` when no line of the list is indented."""
    groups: dict[tuple[int, int], list[Line]] = {}
    for ln in lines:
        groups.setdefault(_group_key(ln), []).append(ln)
    margins = {k: min(ln.x0 for ln in g) for k, g in groups.items()}
    deltas: Counter[int] = Counter()
    for k, g in groups.items():
        for ln in g:
            d = ln.x0 - margins[k]
            if d > cfg.indent_tolerance:
                deltas[(d + 50) // 100] += 1
    if not deltas:
        return None
    indent = 100 * max(deltas.items(), key=lambda kv: (kv[1], -kv[0]))[0]
    flat = {k for k, g in groups.items() if all(ln.x0 - margins[k] <= cfg.indent_tolerance for ln in g)}
    continuation_only: set[tuple[int, int]] = set()
    for k in flat:
        others = [margins[o] for o in groups if o != k and o not in flat and o[1] == k[1]]
        first = groups[k][0].text.lstrip()
        if any(abs(margins[k] - (m + indent)) <= cfg.indent_tolerance for m in others) or (
            first[:1].islower() or first[:1].isdigit()
        ):
            continuation_only.add(k)
    entries: list[list[Line]] = []
    orphans: list[Line] = []
    for ln in lines:
        k = _group_key(ln)
        starts = k not in continuation_only and ln.x0 <= margins[k] + cfg.indent_tolerance
        if starts:
            entries.append([ln])
        elif entries:
            entries[-1].append(ln)
        else:
            orphans.append(ln)
    return [EntryLines(tuple(e), reasons=("entry_split_by_indent",)) for e in entries], orphans


#: The opening of an author-date entry: names (with a comma), a full stop or an opening
#: parenthesis, and the year as the first number (``Chomsky, Noam. 2001.``, ``van Kemenade,
#: Ans. 1987.``, ``Saussure, Ferdinand de. 1916 [1967].``). Matched against the text of an
#: entry's lines joined, since a long author list puts the year on a later line.
AUTHOR_DATE_OPENING_RE: Final = re.compile(
    r"^(?!In\s)(?:[a-z]{1,4}\s+){0,3}[A-Z\u00c0-\u024f][^\d]{0,300}?,[^\d]{0,300}?[.(]\s*"
    r"(?:1[5-9]|20)\d\d[a-z]?(?:\s*\[(?:1[5-9]|20)\d\d\])?[.)]"
)


def _opens(lines: Sequence[Line]) -> bool:
    return AUTHOR_DATE_OPENING_RE.match(" ".join(ln.text.strip() for ln in lines)) is not None


def _spacing(lines: Sequence[Line], cfg: SplitConfig) -> list[EntryLines]:
    """Split a flush-left list at vertical gaps larger than the usual line pitch.

    The gap before the first line of a new column or page cannot be measured. That line
    starts an entry only when (1) at least ``opening_pct`` of the gap-separated entries open
    with :data:`AUTHOR_DATE_OPENING_RE`, (2) the lines from it to the next gap open that way
    too, and (3) the lines of the entry before it already hold a whole opening (so a break
    inside a long author list never starts an entry). Otherwise it continues the entry.
    """
    pitches: Counter[int] = Counter()
    for a, b in pairwise(lines):
        if _group_key(a) == _group_key(b) and b.baseline > a.baseline:
            pitches[b.baseline - a.baseline] += 1
    if not pitches:
        return [EntryLines((ln,), reasons=("entry_split_by_spacing",)) for ln in lines]
    pitch = min(pitches)
    runs: list[list[Line]] = []
    prev: Line | None = None
    for ln in lines:
        gap = prev is None or (
            _group_key(prev) == _group_key(ln) and ln.baseline - prev.baseline > pitch + cfg.gap_tolerance
        )
        if gap:
            runs.append([ln])
        else:
            runs[-1].append(ln)
        prev = ln
    signature = len(runs) >= cfg.min_sequence and 100 * sum(
        1 for r in runs if _opens(r)
    ) >= cfg.opening_pct * len(runs)
    entries: list[list[Line]] = []
    for run in runs:
        cur = [run[0]]
        for k in range(1, len(run)):
            ln = run[k]
            if signature and _group_key(run[k - 1]) != _group_key(ln) and _opens(cur) and _opens(run[k:]):
                entries.append(cur)
                cur = [ln]
            else:
                cur.append(ln)
        entries.append(cur)
    return [EntryLines(tuple(e), reasons=("entry_split_by_spacing",)) for e in entries]


def _anchor_starts(lines: Sequence[Line], anchors: Sequence[AnchorTarget]) -> dict[int, AnchorTarget] | None:
    """Line order -> anchor, when the anchors form a valid split of ``lines``."""
    if not anchors or not lines:
        return None
    starts: dict[int, AnchorTarget] = {}
    orders = {ln.order for ln in lines}
    for a in anchors:
        if a.line_order is None or a.line_order not in orders or a.line_order in starts:
            return None
        starts[a.line_order] = a
    if lines[0].order not in starts:
        return None
    return starts


def _by_anchor(lines: Sequence[Line], starts: Mapping[int, AnchorTarget]) -> list[EntryLines]:
    entries: list[list[Line]] = []
    for ln in lines:
        if ln.order in starts or not entries:
            entries.append([ln])
        else:
            entries[-1].append(ln)
    out: list[EntryLines] = []
    for e in entries:
        a = starts[e[0].order]
        out.append(EntryLines(tuple(e), key=a.key, anchor_name=a.name, reasons=("split_by_hyperref_anchor",)))
    return out


def _with_number(entry: EntryLines, rx: re.Pattern[str] | None) -> EntryLines:
    if rx is None:
        return entry
    m = rx.match(entry.first.text)
    return replace(entry, number=int(m.group(1))) if m else entry


def split_entries(
    lines: Sequence[Line],
    anchors: Sequence[AnchorTarget] = (),
    cfg: SplitConfig = SPLIT_DEFAULTS,
) -> SplitResult:
    """Split reading-ordered reference ``lines`` into entries (see the module docstring)."""
    if not lines:
        return SplitResult(SplitMode.HANGING_INDENT, ())
    texts = [ln.text for ln in lines]
    n_br = sequence_hits(texts, BRACKET_MARKER_RE, cfg.max_gap)
    n_dot = sequence_hits(texts, DOT_MARKER_RE, cfg.max_gap)
    rx: re.Pattern[str] | None = None
    entries: list[EntryLines]
    orphans: list[Line] = []
    best = max(n_br, n_dot)
    marker_lines = sum(
        1 for t in texts if (BRACKET_MARKER_RE if n_br >= n_dot else DOT_MARKER_RE).match(t) is not None
    )
    if best >= cfg.min_sequence or (best >= 1 and best == marker_lines):
        rx = BRACKET_MARKER_RE if n_br >= n_dot else DOT_MARKER_RE
        mode = SplitMode.NUMBERED_BRACKET if rx is BRACKET_MARKER_RE else SplitMode.NUMBERED_DOT
        entries, orphans = _split_numbered(lines, rx, cfg)
    elif (alpha := _alpha_labels(lines, cfg)) is not None:
        mode = SplitMode.ALPHA_LABEL
        entries, orphans = alpha
    else:
        hanging = _hanging_indent(lines, cfg)
        if hanging is not None:
            mode = SplitMode.HANGING_INDENT
            entries, orphans = hanging
        else:
            mode = SplitMode.SPACING
            entries = _spacing(lines, cfg)
    if orphans:
        # Lines before the first detected start are kept as an entry of their own.
        entries = [EntryLines(tuple(orphans), reasons=("orphan_lines",)), *entries]

    diags: list[Diagnostic] = []
    starts = _anchor_starts(lines, anchors)
    if starts is None:
        if anchors:
            placed = sum(1 for a in anchors if a.line_order is not None)
            diags.append(
                diagnostic(
                    "pdf.anchor_mismatch",
                    {"detail": f"{placed} of {len(anchors)} cite destinations mark distinct reference lines"},
                )
            )
        return SplitResult(mode, tuple(entries), tuple(orphans), diagnostics=tuple(diags))

    text_starts = [e.first.order for e in entries]
    agree = not orphans and sorted(starts) == text_starts
    if agree:
        layout_reasons = {"entry_split_by_indent", "entry_split_by_spacing"}
        corroborated: list[EntryLines] = []
        for e in entries:
            a = starts[e.first.order]
            corroborated.append(
                replace(
                    e,
                    key=a.key,
                    anchor_name=a.name,
                    reasons=checked_reasons(r for r in e.reasons if r not in layout_reasons),
                )
            )
        return SplitResult(mode, tuple(corroborated), (), anchors_used=True, anchors_agree=True)
    diags.append(
        diagnostic(
            "pdf.anchor_mismatch",
            {
                "detail": f"the text layout gives {len(entries)} entries, "
                f"the cite destinations give {len(starts)}; the destinations were used"
            },
        )
    )
    anchored = [_with_number(e, rx) for e in _by_anchor(lines, starts)]
    return SplitResult(
        SplitMode.HYPERREF_ANCHOR,
        tuple(anchored),
        (),
        anchors_used=True,
        anchors_agree=False,
        diagnostics=tuple(diags),
    )
