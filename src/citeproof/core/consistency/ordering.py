"""Citation ordering violations: numeric order of first citation (unsrt-like styles), alphabetical
order (author-year), sorted ranges within one citation.

Facts produced here; the rules decide from the style facts (``ctx.style_class``,
``ctx.reference_order``) whether they apply, so the facts are computed for every numeric
citation and every printed list:

* **Citation numbers.** A PDF citation's numbers are its printed numeric labels (ranges were
  expanded by the extractor). A LaTeX citation's numbers are the numbers its keys carry in the
  printed list: the label of the ``.bbl``/``thebibliography`` item with that key (``[n]`` for
  an unlabelled item), else the label of the PDF reference aligned to the key's entry (or
  whose hyperref destination names the key).
* **First-citation order** (``CitationFacts.order_violation_labels``, CP-STYLE-002;
  ``DocumentFacts.numeric_order_violations``). In a list numbered in order of first citation,
  the numbers first cited, read in document order, must increase. The minimal set of
  numbers out of sequence is the complement of a longest increasing subsequence of the
  first-citation sequence (patience sorting; among equally long subsequences the one that
  ends with the smallest numbers is kept, deterministically). So ``2, 3, 4, 5, 1`` flags only
  ``1`` and ``5, 1, 2, 3, 4`` only ``5``. Within one LaTeX citation the keys are read in written
  order (bibtex numbers them so); within one printed citation in ascending order.
* **Sorted citation groups** (``CitationFacts.labels_sorted``, CP-STYLE-009): the printed
  numbers of one PDF citation are in ascending order. ``None`` for a non-numeric citation
  and for LaTeX citations (the printed order depends on the citation package).
* **Printed lists** (stage findings, one list per artifact; PDF reference lists when a PDF was
  given, else ``.bbl`` and ``thebibliography`` lists):

  - ``consistency.numbering_gap`` (CP-STYLE-006): a fully numeric list whose numbers skip a
    value (one finding per run of missing numbers);
  - ``consistency.duplicate_label`` (CP-STYLE-007): two references with the same printed
    label (numeric or alphabetic), or, in an unlabelled author-year list, the same in-text
    form (first author, ``et al.``/second author, year with suffix);
  - ``consistency.sort_order`` (CP-STYLE-008): references not in alphabetical order of the
    first author's family name (the longest non-decreasing subsequence is kept; the key is
    taken with and without name particles, and the reading with fewer misplaced references
    wins, since bibtex sorts "von Neumann" under *v* and biblatex under *N*). The name is read
    from the reference's ``.bib`` entry when there is one (same key, or aligned), because the
    style sorted on it; a printed name in given-family order does not show where the family
    name starts (``Le Van Huy``).

  Discriminators are member logical keys, never a printed number or a list position.
"""

from __future__ import annotations

import bisect
import itertools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from citeproof.core.consistency.alignment import KEYED_RENDERINGS, SOURCES, anchor_key_of, label_key
from citeproof.core.consistency.coverage import (
    PDF_VIAS,
    WILDCARD,
    display_key,
    first_person,
    numeric_label,
    printed_lists,
)
from citeproof.core.normalize.names import fold_name
from citeproof.model.citation import CitationOccurrence, occurrence_sort_key
from citeproof.model.document import Document
from citeproof.model.links import RecordLink
from citeproof.model.record import BibRecord
from citeproof.model.rules_context import SubFinding

__all__ = [
    "DUPLICATE_LABEL",
    "NUMBERING_GAP",
    "SORT_ORDER",
    "Ordering",
    "analyze_ordering",
    "citation_numbers",
    "duplicate_label_findings",
    "first_citation_violations",
    "increasing_subsequence",
    "key_numbers",
    "labels_sorted",
    "numbering_gap_findings",
    "sort_order_findings",
]

NUMBERING_GAP: Final = "consistency.numbering_gap"
DUPLICATE_LABEL: Final = "consistency.duplicate_label"
SORT_ORDER: Final = "consistency.sort_order"

_DETAIL_LIMIT: Final = 5


# -- sequences ----------------------------------------------------------------------------------------


def increasing_subsequence(values: Sequence[int], *, strict: bool = True) -> tuple[int, ...]:
    """Indexes of a longest increasing (``strict``) or non-decreasing subsequence of ``values``
    (patience sorting with predecessor links; deterministic)."""
    tails: list[int] = []  # tails[k] = value ending the best subsequence of length k + 1
    tail_idx: list[int] = []
    prev: list[int] = [-1] * len(values)
    for i, v in enumerate(values):
        pos = bisect.bisect_left(tails, v) if strict else bisect.bisect_right(tails, v)
        if pos == len(tails):
            tails.append(v)
            tail_idx.append(i)
        else:
            tails[pos] = v
            tail_idx[pos] = i
        prev[i] = tail_idx[pos - 1] if pos > 0 else -1
    out: list[int] = []
    i = tail_idx[-1] if tail_idx else -1
    while i >= 0:
        out.append(i)
        i = prev[i]
    return tuple(reversed(out))


# -- citation numbers -------------------------------------------------------------------------------


def key_numbers(document: Document, links: Sequence[RecordLink] = ()) -> dict[str, int]:
    """Casefolded citation key -> number in the printed numeric list (see the module docstring).
    Keys whose list is not numeric are absent."""
    out: dict[str, int] = {}
    lists = printed_lists(document)
    if not lists:
        return out
    first = lists[0]
    numbers = [numeric_label(r.label) for r in first]
    if not first or any(n is None for n in numbers):
        return out
    if first[0].source_format in KEYED_RENDERINGS:
        for r, n in zip(first, numbers, strict=True):
            if r.key and n is not None:
                out.setdefault(r.key.casefold(), n)
        return out
    by_id = {r.record_id: r for r in document.records}
    keys_of: dict[str, list[str]] = {}
    for link in links:
        left = by_id.get(link.left_record_id)
        if left is not None and left.key and left.source_format in (*SOURCES, *KEYED_RENDERINGS):
            keys_of.setdefault(link.right_record_id, []).append(left.key)
    for r, n in zip(first, numbers, strict=True):
        assert n is not None
        anchor = anchor_key_of(r)
        for key in (*([anchor] if anchor else []), *keys_of.get(r.record_id, [])):
            out.setdefault(key.casefold(), n)
    return out


def citation_numbers(
    occ: CitationOccurrence, numbers_of_keys: Mapping[str, int]
) -> tuple[tuple[int, ...], bool] | None:
    """The numbers one citation cites, in reading order, and whether they are printed (PDF);
    ``None`` when the citation is not numeric."""
    if occ.via in PDF_VIAS:
        nums = [numeric_label(lb) for lb in occ.labels]
        if not nums or any(n is None for n in nums):
            return None
        return tuple(n for n in nums if n is not None), True
    keys = [k for k in occ.keys if k != WILDCARD]
    if not keys or occ.command == "nocite":
        return None
    found = [numbers_of_keys.get(k.casefold()) for k in keys]
    if any(n is None for n in found):
        return None
    return tuple(n for n in found if n is not None), False


def labels_sorted(numbers: Sequence[int]) -> bool:
    """Whether the printed numbers of one citation are in ascending order."""
    return all(a <= b for a, b in itertools.pairwise(numbers))


def first_citation_violations(
    sequence: Sequence[tuple[str, tuple[int, ...], bool]],
) -> dict[str, tuple[int, ...]]:
    """Occurrence id -> numbers first cited there out of sequence, for a document-ordered
    sequence of ``(occurrence id, numbers, printed)``."""
    seen: set[int] = set()
    firsts: list[tuple[str, int]] = []
    for oid, nums, printed in sequence:
        new: list[int] = []
        for n in sorted(nums) if printed else nums:
            if n not in seen:
                seen.add(n)
                new.append(n)
        firsts.extend((oid, n) for n in new)
    keep = set(increasing_subsequence([n for _, n in firsts]))
    out: dict[str, list[int]] = {}
    for i, (oid, n) in enumerate(firsts):
        if i not in keep:
            out.setdefault(oid, []).append(n)
    return {oid: tuple(sorted(v)) for oid, v in out.items()}


# -- printed lists ------------------------------------------------------------------------------------


def _short(record: BibRecord) -> str:
    title = record.field_value("title")
    name = display_key(record)
    if title:
        title = " ".join(title.split())
        if len(title) > 60:
            title = title[:57].rstrip() + "..."
        return f"{name} ('{title}')"
    return name


def _ranges(numbers: Sequence[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for n in sorted(numbers):
        if out and n == out[-1][1] + 1:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out


def numbering_gap_findings(records: Sequence[BibRecord]) -> tuple[SubFinding, ...]:
    """CP-STYLE-006 over one printed list (in printed order)."""
    numbers = [numeric_label(r.label) for r in records]
    if not records or any(n is None for n in numbers):
        return ()
    numbered = sorted(
        ((n, r) for r, n in zip(records, numbers, strict=True) if n is not None), key=lambda p: p[0]
    )
    present = {n for n, _ in numbered}
    missing = sorted(set(range(1, max(present) + 1)) - present)
    findings: list[SubFinding] = []
    for lo, hi in _ranges(missing):
        after = next(r for n, r in numbered if n > hi)  # the maximum is present, so one exists
        span = str(lo) if lo == hi else f"{lo}-{hi}"
        findings.append(
            SubFinding(
                discriminator=f"before:{after.logical_key or after.record_id}",
                original=span,
                message_args={"detail": f"{span} (before {after.label or display_key(after)})"},
                location=after.location,
            )
        )
    return tuple(sorted(findings, key=lambda s: s.discriminator))


def _printed_year(record: BibRecord) -> str | None:
    """The year as printed, with the disambiguation suffix of author-year styles (``2015a``):
    the extracted ``year`` value drops the letter, the reference text right after it keeps it."""
    year = record.field_value("year")
    if year is None:
        return str(record.issued.year) if record.issued is not None else None
    fv = record.fields.get("year")
    span = fv.text_span if fv is not None else None
    raw = record.raw_text or ""
    if span is not None and span[1] < len(raw) and raw[span[0] : span[1]] == year:
        after = raw[span[1] : span[1] + 2]
        if after[:1].isalpha() and after[:1].islower() and not after[1:2].isalpha():
            return year + after[:1]
    return year


def _author_year_form(record: BibRecord) -> str | None:
    people = [p for p in record.authors if not p.is_others] or [p for p in record.editors if not p.is_others]
    year = _printed_year(record)
    if not people or not year:
        return None
    first = fold_name(people[0].literal or " ".join(x for x in (people[0].von, people[0].family) if x))
    if not first:
        return None
    truncated = any(p.is_others for p in record.authors)
    if len(people) >= 3 or truncated:
        who = f"{first} et al"
    elif len(people) == 2:
        second = fold_name(people[1].literal or " ".join(x for x in (people[1].von, people[1].family) if x))
        who = f"{first} and {second}"
    else:
        who = first
    return f"{who} {fold_name(year)}"


def duplicate_label_findings(records: Sequence[BibRecord]) -> tuple[SubFinding, ...]:
    """CP-STYLE-007 over one printed list."""
    labelled = all(r.label for r in records)
    groups: dict[str, list[BibRecord]] = {}
    shown: dict[str, str] = {}
    for r in records:
        if labelled:
            key = label_key(r.label)
            text = r.label or ""
        else:
            key = _author_year_form(r)
            text = display_key(r)
        if key is None:
            continue
        groups.setdefault(key, []).append(r)
        shown.setdefault(key, text)
    findings: list[SubFinding] = []
    for key, members in groups.items():
        if len(members) < 2:
            continue
        lks = sorted(m.logical_key or m.record_id for m in members)
        names = "; ".join(_short(m) for m in members[:_DETAIL_LIMIT])
        findings.append(
            SubFinding(
                discriminator="dup:" + ",".join(lks),
                original=shown[key],
                message_args={"detail": f"'{shown[key]}' ({len(members)} references: {names})"},
                location=members[1].location,
            )
        )
    return tuple(sorted(findings, key=lambda s: s.discriminator))


def _sort_keys(record: BibRecord) -> tuple[str, str] | None:
    person = first_person(record)
    if person is None:
        return None
    if person.literal:
        key = fold_name(person.literal)
        return (key, key) if key else None
    with_von = fold_name(" ".join(x for x in (person.von, person.family) if x))
    without = fold_name(person.family or "")
    if not with_von:
        return None
    return with_von, without or with_von


def sort_order_findings(
    records: Sequence[BibRecord], sources: Mapping[str, BibRecord] | None = None
) -> tuple[SubFinding, ...]:
    """CP-STYLE-008 over one printed list (in printed order). ``sources`` maps a printed
    record id to its ``.bib`` entry: the style sorted on the entry's names, so they give the
    sort key (a printed ``Le Van Huy`` does not show whether the family name is ``Huy`` or
    ``Van Huy``)."""
    src = sources or {}
    keyed = [(r, k) for r in records if (k := _sort_keys(src.get(r.record_id, r))) is not None]
    if len(keyed) < 2:
        return ()
    best: tuple[set[int], int] | None = None
    for variant in (0, 1):
        values = [k[variant] for _, k in keyed]
        ranks = {v: i for i, v in enumerate(sorted(set(values)))}
        keep = set(increasing_subsequence([ranks[v] for v in values], strict=False))
        if best is None or len(keep) > len(best[0]):
            best = (keep, variant)
    assert best is not None
    keep, variant = best
    findings: list[SubFinding] = []
    for i, (r, k) in enumerate(keyed):
        if i in keep:
            continue
        prev = keyed[i - 1][0] if i > 0 else None
        where = f"after {display_key(prev)}" if prev is not None else "first"
        where += ", out of alphabetical order"
        findings.append(
            SubFinding(
                discriminator=f"misplaced:{r.logical_key or r.record_id}",
                original=k[variant],
                message_args={"detail": f"{display_key(r)} is listed {where}"},
                location=r.location,
            )
        )
    return tuple(sorted(findings, key=lambda s: s.discriminator))


# -- the whole document ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Ordering:
    """Ordering facts of a document: per-citation violations and sortedness, the document count
    of violations (``None`` without numeric citations) and the list findings by code."""

    violations: Mapping[str, tuple[int, ...]]
    sorted_labels: Mapping[str, bool]
    violation_count: int | None
    findings: Mapping[str, tuple[SubFinding, ...]]


def _source_entries(document: Document, links: Sequence[RecordLink]) -> dict[str, BibRecord]:
    """Printed record id -> its ``.bib`` entry: the entry with the same key (keyed renderings),
    else the entry the alignment linked to it."""
    by_id = {r.record_id: r for r in document.records}
    by_key: dict[str, BibRecord] = {}
    for r in document.records:
        if r.key and r.source_format in SOURCES:
            by_key.setdefault(r.key.casefold(), r)
    out: dict[str, BibRecord] = {}
    for link in sorted(links, key=lambda li: (li.right_record_id, li.left_record_id)):
        left = by_id.get(link.left_record_id)
        if left is not None and left.source_format in SOURCES:
            out.setdefault(link.right_record_id, left)
    for r in document.records:
        if r.source_format in SOURCES or not r.key:
            continue
        source = by_key.get(r.key.casefold())
        if source is not None:
            out[r.record_id] = source
    return out


def analyze_ordering(document: Document, links: Sequence[RecordLink] = ()) -> Ordering:
    """Every ordering fact of ``document``."""
    numbers_of_keys = key_numbers(document, links)
    by_artifact: dict[str, list[tuple[str, tuple[int, ...], bool]]] = {}
    sorted_labels: dict[str, bool] = {}
    for occ in sorted(document.citations, key=lambda c: occurrence_sort_key(c.occurrence_id)):
        found = citation_numbers(occ, numbers_of_keys)
        if found is None:
            continue
        nums, printed = found
        by_artifact.setdefault(occ.occurrence_id.split(":", 1)[0], []).append(
            (occ.occurrence_id, nums, printed)
        )
        if printed:
            sorted_labels[occ.occurrence_id] = labels_sorted(nums)
    violations: dict[str, tuple[int, ...]] = {}
    for _, seq in sorted(by_artifact.items()):
        violations.update(first_citation_violations(seq))
    count = sum(len(v) for v in violations.values()) if by_artifact else None
    findings: dict[str, list[SubFinding]] = {NUMBERING_GAP: [], DUPLICATE_LABEL: [], SORT_ORDER: []}
    sources = _source_entries(document, links)
    for records in printed_lists(document):
        findings[NUMBERING_GAP].extend(numbering_gap_findings(records))
        findings[DUPLICATE_LABEL].extend(duplicate_label_findings(records))
        findings[SORT_ORDER].extend(sort_order_findings(records, sources))
    return Ordering(
        violations=violations,
        sorted_labels=sorted_labels,
        violation_count=count,
        findings={code: tuple(sorted(v, key=lambda s: s.discriminator)) for code, v in findings.items() if v},
    )
