"""Canonical member selection (research note 11 section 5.1; ARCHITECTURE.md section 23 step 4).

The canonical member of a group maximizes this lexicographic order:

1. ``most_cited``: the most ``\\cite`` uses in the manuscript (only when citation counts are
   known and ``duplicates.prefer_most_cited_key`` is on), which keeps the author's preferred
   key and minimizes migration edits;
2. ``verified_doi``: the record has a DOI and its verification verdict is ``VERIFIED`` or
   ``VERIFIED_WITH_CORRECTIONS``;
3. ``published_version``: the record is not a preprint;
4. ``completeness``: the number of non-empty fields among author, title, year (or date),
   venue (journal, journaltitle or booktitle), volume, number, pages, doi and publisher;
5. ``file_order``: earliest in the input (artifact path, then position in the file);
6. ``key``: lexicographically smallest citation key (then record id).

``canonical_reason`` lists, for every criterion evaluated, ``<criterion>=tie`` while the
leading candidates are tied and ``<criterion>=decided`` at the criterion that selects the
canonical member.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

__all__ = ["COMPLETENESS_FIELDS", "CanonicalCandidate", "select_canonical"]

#: Field groups counted by the completeness criterion (any field of a group counts once).
COMPLETENESS_FIELDS: Final[tuple[tuple[str, ...], ...]] = (
    ("author",),
    ("title",),
    ("year", "date"),
    ("journal", "journaltitle", "booktitle"),
    ("volume",),
    ("number", "issue"),
    ("pages",),
    ("doi",),
    ("publisher",),
)


@dataclass(frozen=True, slots=True)
class CanonicalCandidate:
    """The facts canonical selection needs about one member."""

    record_id: str
    key: str | None
    citation_count: int | None
    verified_doi: bool
    published: bool
    completeness: int
    file_order: tuple[str, int]


#: Sort key: (most cited, verified DOI, published, completeness, (path, position), (key, id)).
_SortKey = tuple[int, int, int, int, tuple[str, int], tuple[str, str]]
_NAMES: Final = ("most_cited", "verified_doi", "published_version", "completeness", "file_order", "key")


def _sort_key(c: CanonicalCandidate, use_citations: bool) -> _SortKey:
    """Smaller is better. Without known citation counts the first criterion is constant."""
    return (
        -(c.citation_count or 0) if use_citations else 0,
        0 if c.verified_doi else 1,
        0 if c.published else 1,
        -c.completeness,
        c.file_order,
        (c.key if c.key is not None else "\uffff", c.record_id),
    )


def select_canonical(
    candidates: Sequence[CanonicalCandidate], *, prefer_most_cited: bool = True
) -> tuple[str, tuple[str, ...]]:
    """``(canonical record id, canonical_reason)`` for a group's members."""
    if not candidates:
        raise ValueError("a group needs members")
    use_citations = prefer_most_cited and all(c.citation_count is not None for c in candidates)
    keyed = sorted(((_sort_key(c, use_citations), c) for c in candidates), key=lambda kc: kc[0])
    winner_key, winner = keyed[0]
    reasons: list[str] = []
    for idx, name in enumerate(_NAMES):
        if idx == 0 and not use_citations:
            continue
        leaders = [c for k, c in keyed if k[: idx + 1] == winner_key[: idx + 1]]
        if len(leaders) == 1:
            reasons.append(f"{name}=decided")
            break
        reasons.append(f"{name}=tie")
    return winner.record_id, tuple(reasons)
