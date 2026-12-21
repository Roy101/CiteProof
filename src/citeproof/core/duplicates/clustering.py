"""Greedy constrained union-find (docs/research/11 section 2.4; ARCHITECTURE.md section 23 step 3).

Merge edges are the ``confirmed`` and ``probable`` pair decisions. They are processed in
batches of equal strength ``(class rank, -weight)`` (confirmed before probable, stronger weight
first); within a batch, edges are taken in the order of their endpoints' *tie keys*,
content-derived identities supplied by the caller (logical key and record text), so the result
does not depend on the order of the input file, of the edges or of the record ids. Two
clusters are merged only when **no** cross-cluster member pair is forbidden; the predicate is
evaluated for every such pair at merge time, independently of blocking, so a record with DOI
*x* and a record with DOI *y* are never joined through a third record without a DOI. A refused
merge is logged with the forbidden pairs and their reasons.

A cluster that has equally strong edges, within one batch, into two or more clusters that may
not be merged with each other is *ambiguous*: none of those edges is applied (picking one would
depend on an arbitrary order), and the ambiguity is reported instead.

A cluster's class is ``confirmed`` when every edge that merged it (its spanning forest, which
prefers confirmed edges) is confirmed, else ``probable``. Edges between records that were
already in one cluster are kept separately as ``redundant_edges`` and do not change the class.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import Final

from citeproof.model.duplicates import PairDecision
from citeproof.model.enums import DuplicateClass

__all__ = [
    "Ambiguity",
    "Cluster",
    "ClusterResult",
    "Forbidden",
    "Refusal",
    "all_pairs",
    "cluster",
    "cluster_records",
    "edge_sort_key",
]

_RANK: Final[Mapping[DuplicateClass, int]] = {DuplicateClass.CONFIRMED: 0, DuplicateClass.PROBABLE: 1}

#: ``forbidden(x, y)`` -> the reasons two records may never share a cluster (empty: allowed).
Forbidden = Callable[[str, str], tuple[str, ...]]

Violation = tuple[str, str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class Refusal:
    """A merge refused because member pairs of the two clusters are forbidden."""

    a: str
    b: str
    violations: tuple[Violation, ...]


@dataclass(frozen=True, slots=True)
class Ambiguity:
    """Equally strong edges from ``members`` into clusters that cannot be merged with each other
    (``candidates``: the members of each such cluster); none of the edges was applied."""

    members: tuple[str, ...]
    candidates: tuple[tuple[str, ...], ...]
    violations: tuple[Violation, ...]


@dataclass(frozen=True, slots=True)
class Cluster:
    """A merged cluster of at least two records, its class, merge edges and refusals."""

    members: tuple[str, ...]
    cls: DuplicateClass
    edges: tuple[PairDecision, ...]
    refusals: tuple[Refusal, ...]
    redundant_edges: tuple[PairDecision, ...] = ()
    ambiguities: tuple[Ambiguity, ...] = ()


@dataclass(frozen=True, slots=True)
class ClusterResult:
    """The clusters plus every ambiguity (also those of records left in no cluster)."""

    clusters: tuple[Cluster, ...]
    ambiguities: tuple[Ambiguity, ...]


def edge_sort_key(d: PairDecision) -> tuple[int, int, str, str]:
    """``(class rank, -weight, a, b)``: confirmed first, then stronger weight, then ids."""
    return (_RANK[d.cls], -(d.fs_weight or 0), d.a, d.b)


def cluster_records(
    record_ids: Iterable[str],
    decisions: Iterable[PairDecision],
    forbidden: Forbidden,
    *,
    tie_keys: Mapping[str, str] | None = None,
) -> tuple[Cluster, ...]:
    """The clusters of :func:`cluster` (with at least two members, sorted by first member)."""
    return cluster(record_ids, decisions, forbidden, tie_keys=tie_keys).clusters


def cluster(
    record_ids: Iterable[str],
    decisions: Iterable[PairDecision],
    forbidden: Forbidden,
    *,
    tie_keys: Mapping[str, str] | None = None,
) -> ClusterResult:
    """Cluster ``record_ids`` along the merge edges in ``decisions``.

    ``tie_keys`` maps record ids to content-derived identities that order edges of equal
    strength (a record without one uses its id). Returns the clusters with at least two members,
    sorted by their first member; members are sorted. Refusals and ambiguities are attached to
    every resulting cluster that contains one of the records involved.
    """
    ids = sorted(set(record_ids))
    ties = tie_keys or {}
    parent: dict[str, str] = {i: i for i in ids}
    members: dict[str, list[str]] = {i: [i] for i in ids}
    edges_of: dict[str, list[PairDecision]] = {i: [] for i in ids}
    redundant: list[PairDecision] = []
    refusals: list[Refusal] = []
    ambiguities: list[Ambiguity] = []
    cache: dict[tuple[str, str], tuple[str, ...]] = {}

    def tie(x: str) -> tuple[str, str]:
        return (ties.get(x, x), x)

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def check(x: str, y: str) -> tuple[str, ...]:
        pair = (x, y) if x < y else (y, x)
        if pair not in cache:
            cache[pair] = forbidden(*pair)
        return cache[pair]

    def violations_between(ra: str, rb: str) -> list[Violation]:
        out: list[Violation] = []
        for x in members[ra]:
            for y in members[rb]:
                reasons = check(x, y)
                if reasons:
                    lo, hi = (x, y) if x < y else (y, x)
                    out.append((lo, hi, reasons))
        return out

    def edge_order(d: PairDecision) -> tuple[int, int, tuple[tuple[str, str], tuple[str, str]]]:
        ends = sorted((tie(d.a), tie(d.b)))
        return (_RANK[d.cls], -(d.fs_weight or 0), (ends[0], ends[1]))

    edges = sorted(
        (d for d in decisions if d.cls in _RANK and d.a in parent and d.b in parent), key=edge_order
    )
    for _, batch_iter in groupby(edges, key=lambda d: edge_order(d)[:2]):
        batch = list(batch_iter)
        # Ambiguity: a cluster with edges of this strength into clusters that cannot be merged.
        partners: dict[str, set[str]] = {}
        for d in batch:
            ra, rb = find(d.a), find(d.b)
            if ra != rb:
                partners.setdefault(ra, set()).add(rb)
                partners.setdefault(rb, set()).add(ra)
        blocked: set[str] = set()
        for root in sorted(partners, key=lambda r: min(tie(m) for m in members[r])):
            others = sorted(partners[root], key=lambda r: min(tie(m) for m in members[r]))
            found: list[Violation] = []
            bad: set[str] = set()
            for i, p in enumerate(others):
                for q in others[i + 1 :]:
                    v = violations_between(p, q)
                    if v:
                        found.extend(v)
                        bad.update((p, q))
            if found:
                blocked.add(root)
                ambiguities.append(
                    Ambiguity(
                        members=tuple(sorted(members[root])),
                        candidates=tuple(sorted(tuple(sorted(members[r])) for r in bad)),
                        violations=tuple(sorted(set(found))),
                    )
                )
        for d in batch:
            ra, rb = find(d.a), find(d.b)
            if ra == rb:
                redundant.append(d)
                continue
            if ra in blocked or rb in blocked:
                continue
            violations = violations_between(ra, rb)
            if violations:
                refusals.append(Refusal(d.a, d.b, tuple(sorted(violations))))
                continue
            root, other = (ra, rb) if ra < rb else (rb, ra)
            parent[other] = root
            members[root] = sorted(members[root] + members.pop(other))
            edges_of[root] = [*edges_of[root], *edges_of.pop(other), d]

    out: list[Cluster] = []
    for root in sorted(members):
        group = members[root]
        if len(group) < 2:
            continue
        own = sorted(edges_of[root], key=lambda e: (e.a, e.b))
        cls = (
            DuplicateClass.CONFIRMED
            if all(e.cls is DuplicateClass.CONFIRMED for e in own)
            else DuplicateClass.PROBABLE
        )
        in_group = set(group)
        mine = tuple(
            sorted((r for r in refusals if r.a in in_group or r.b in in_group), key=lambda r: (r.a, r.b))
        )
        extra = tuple(sorted((e for e in redundant if e.a in in_group), key=lambda e: (e.a, e.b)))
        amb = tuple(
            sorted(
                (x for x in ambiguities if in_group & {*x.members, *(m for c in x.candidates for m in c)}),
                key=lambda x: (x.members, x.candidates),
            )
        )
        out.append(
            Cluster(
                members=tuple(group),
                cls=cls,
                edges=tuple(own),
                refusals=mine,
                redundant_edges=extra,
                ambiguities=amb,
            )
        )
    return ClusterResult(
        clusters=tuple(sorted(out, key=lambda c: c.members)),
        ambiguities=tuple(sorted(ambiguities, key=lambda x: (x.members, x.candidates))),
    )


def all_pairs(members: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """Every ordered member pair ``(a, b)`` with ``a < b``."""
    ordered = sorted(members)
    return tuple((ordered[i], ordered[j]) for i in range(len(ordered)) for j in range(i + 1, len(ordered)))
