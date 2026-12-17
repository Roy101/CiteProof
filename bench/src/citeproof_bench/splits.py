"""The frozen dev / validation / test split (EVALUATION.md section 2.3).

The split is a deterministic function of the gold work, so every variant of one work
(corruptions, wrong-DOI and hybrid derivations, duplicates) lands in the same split::

    split(work) = bucket(SHA-256("citeproof-bench/split/v1" || canonical(work))) mod 100
                  0-29 -> dev,  30-49 -> validation,  50-99 -> test

``canonical(work)`` is the pool's stable ``work_id`` (for example ``doi:10.1145/3292500`` or
``dblp:conf/nips/VaswaniSPUJGKP17``) for genuine works, and the generator case id for
synthetic items that describe no real work. The salt is versioned; changing it creates a new
benchmark major version.

**Split v2** (benchmark v2) fixes a leak of v1: the gold work id of a preprint and of its
published version differ, so versions of one work could fall into different splits. In v2
the split unit is the connected component of the pool's relation graph (preprint, published
and extended versions, errata), of shared identifiers (DOI, arXiv id) and of equal normalized
titles (at least three tokens). Every work of a component takes the split of its smallest
work id under the v2 salt (:class:`SplitScheme`)::

    split_v2(work) = split(SHA-256("citeproof-bench/split/v2" || min(component(work))))
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from citeproof_bench.pools import PoolWork

__all__ = [
    "SPLITS",
    "SPLIT_SALT",
    "SPLIT_SALT_V2",
    "Split",
    "SplitScheme",
    "bucket",
    "split_for",
    "split_units",
]

Split = Literal["dev", "validation", "test"]

SPLIT_SALT: Final = "citeproof-bench/split/v1"
SPLIT_SALT_V2: Final = "citeproof-bench/split/v2"
SPLITS: Final[tuple[Split, ...]] = ("dev", "validation", "test")
#: Titles with fewer tokens do not join two works into one split unit.
MIN_TITLE_TOKENS: Final = 3


def bucket(canonical: str, salt: str = SPLIT_SALT) -> int:
    """The bucket 0-99 of a canonical work id."""
    if not canonical:
        raise ValueError("a split needs a non-empty canonical work id")
    raw = hashlib.sha256((salt + canonical).encode("utf-8")).digest()
    return int.from_bytes(raw[:8], "big") % 100


def split_for(canonical: str, salt: str = SPLIT_SALT) -> Split:
    """The split of a canonical work id."""
    b = bucket(canonical, salt)
    if b < 30:
        return "dev"
    if b < 50:
        return "validation"
    return "test"


def split_units(works: Iterable[PoolWork]) -> dict[str, str]:
    """Work id -> split unit (the smallest work id of its connected component).

    Two works are joined when one names the other in a relation, when they share a DOI or an
    arXiv id, or when their normalized titles (at least :data:`MIN_TITLE_TOKENS` tokens) are
    equal. Relation targets that are not pool works are joined too, so a later pool that holds
    them finds the same unit.
    """
    from citeproof_bench.generators.text import title_key

    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if rb < ra:
                ra, rb = rb, ra
            parent[rb] = ra

    owner: dict[str, str] = {}
    ids: list[str] = []
    for w in sorted(works, key=lambda w: w.work_id):
        ids.append(w.work_id)
        find(w.work_id)
        for r in w.relations:
            union(w.work_id, r.work_id)
        keys: set[str] = set()
        if w.fields.doi:
            keys.add(f"doi:{w.fields.doi.lower()}")
        if w.fields.arxiv:
            keys.add(f"arxiv:{w.fields.arxiv.lower()}")
        for scheme in ("doi", "arxiv"):
            if scheme in w.identifiers:
                keys.add(f"{scheme}:{w.identifiers[scheme].lower()}")
        tk = title_key(w.fields.title or "")
        if len(tk.split()) >= MIN_TITLE_TOKENS:
            keys.add(f"title:{tk}")
        for k in sorted(keys):
            if k in owner:
                union(w.work_id, owner[k])
            else:
                owner[k] = w.work_id
    return {i: find(i) for i in sorted(set(ids) | set(parent))}


@dataclass(frozen=True)
class SplitScheme:
    """A split function: a salt and, for split v2, the split unit of every pool work."""

    salt: str = SPLIT_SALT
    units: dict[str, str] = field(default_factory=dict)

    def unit(self, canonical: str) -> str:
        return self.units.get(canonical, canonical)

    def split(self, canonical: str) -> Split:
        return split_for(self.unit(canonical), self.salt)

    @classmethod
    def v2(cls, works: Iterable[PoolWork]) -> SplitScheme:
        return cls(SPLIT_SALT_V2, split_units(works))
