"""Clustering does not depend on the order of the input file: record ids follow file positions,
so reordering a file re-assigns them, and the groups, classes and migrations must not change.
A record that matches two mutually exclusive clusters equally well is left unmerged and
reported. A cluster's class comes from the edges that formed it."""

from __future__ import annotations

from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.core.duplicates.clustering import cluster
from citeproof.model.duplicates import PairDecision
from citeproof.model.enums import DuplicateClass
from tests.unit.duplicates.helpers import run

AU = "author = {Doe, Jane and Roe, Richard}, year = {2020}, journal = {Journal of Foo}, volume = {3}, pages = {1--20}"
A = f"@article{{A, title = {{Robust widget estimation}}, {AU}, doi = {{10.1000/x}}}}"
B = f"@article{{B, title = {{Robust widget estimation}}, {AU}}}"
C = f"@article{{C, title = {{Robust widget estimation}}, {AU}, doi = {{10.1000/y}}}}"


def _summary(text: str) -> tuple[Any, ...]:
    result, recs = run(text)
    keys = {rid: r.key for rid, r in recs.items()}
    groups = sorted(
        (g.cls.value, tuple(sorted(keys[m.record_id] or "" for m in g.members)), keys[g.canonical_record_id])
        for g in result.groups
    )
    moves = sorted(
        (m.from_key, m.to_key, m.cls.value)
        for m in (result.migration_map.migrations if result.migration_map else ())
    )
    return tuple(groups), tuple(moves), result.refused_merges


def test_equally_strong_matches_into_conflicting_records_are_left_undecided() -> None:
    first = _summary("\n".join([A, B, C]))
    second = _summary("\n".join([C, B, A]))
    assert first == second
    groups, moves, refused = first
    assert groups == () and moves == ()
    assert len(refused) == 1 and "B left undecided" in refused[0] and "doi.conflict" in refused[0]


ENTRIES = [
    "@article{k1, title = {Sparse attention for long documents}, author = {Doe, Jane and Roe, Richard}, "
    "journal = {Transactions of the ACL}, year = {2021}, doi = {10.1000/aaa}}",
    "@article{k2, title = {Sparse attention for long documents}, author = {Doe, J. and Roe, R.}, "
    "journal = {Transactions of the ACL}, year = {2021}, pages = {11--29}}",
    "@article{k3, title = {Sparse Attention for Long Documents}, author = {Jane Doe and Richard Roe}, "
    "journal = {Transactions of the ACL}, year = {2021}, pages = {11--29}, doi = {10.1000/bbb}}",
    "@article{k4, title = {Sparse attention for long documents}, author = {Doe, Jane and Roe, Richard}, "
    "journal = {Transactions of the ACL}, year = {2021}}",
    "@misc{k5, title = {Sparse attention for long documents}, author = {Doe, Jane and Roe, Richard}, "
    "year = {2021}, eprint = {2101.00001}, archivePrefix = {arXiv}}",
    "@article{k6, title = {Robust widget estimation}, author = {Doe, Jane}, journal = {Journal of Foo}, "
    "year = {2020}, doi = {10.1000/x}}",
    "@article{k7, title = {Robust widget estimation}, author = {Doe, J.}, journal = {J. of Foo}, year = {2020}}",
    "@article{k8, title = {Robust widget estimation}, author = {Doe, Jane}, journal = {Journal of Foo}, "
    "year = {2020}, doi = {10.1000/y}}",
]


@settings(max_examples=40, deadline=None)
@given(order=st.permutations(list(range(len(ENTRIES)))))
def test_reordering_the_source_file_does_not_change_the_result(order: list[int]) -> None:
    """Reordering the file re-assigns every record id (artifact:ordinal)."""
    base = _summary("\n".join(ENTRIES))
    again = _summary("\n".join(ENTRIES[i] for i in order))
    assert again[:2] == base[:2]
    assert sorted(again[2]) == sorted(base[2])


def _edge(a: str, b: str, cls: str, weight: int) -> PairDecision:
    lo, hi = sorted((a, b))
    return PairDecision.model_validate({"a": lo, "b": hi, "class": cls, "fs_weight": weight})


edges = st.lists(
    st.tuples(
        st.integers(0, 5),
        st.integers(0, 5),
        st.sampled_from(["confirmed", "probable"]),
        st.sampled_from([1000, 2000, 3000]),
    ),
    max_size=12,
)
bans = st.sets(st.tuples(st.integers(0, 5), st.integers(0, 5)), max_size=4)


@settings(max_examples=200, deadline=None)
@given(raw=edges, banned=bans, relabel=st.permutations(list(range(6))))
def test_clustering_is_invariant_under_record_id_relabeling(
    raw: list[tuple[int, int, str, int]], banned: set[tuple[int, int]], relabel: list[int]
) -> None:
    """Records keep their content (tie key) while their ids are permuted, as when a file is
    reordered; ties of equal strength are common here (three weights only)."""
    content = [f"content-{i}" for i in range(6)]

    def solve(ids: list[str]) -> set[tuple[frozenset[str], str]]:
        decisions: dict[tuple[str, str], PairDecision] = {}
        for x, y, cls, w in raw:
            if x != y:
                d = _edge(ids[x], ids[y], cls, w)
                decisions[(d.a, d.b)] = d
        banned_ids = {frozenset((ids[x], ids[y])) for x, y in banned if x != y}

        def forbidden(x: str, y: str) -> tuple[str, ...]:
            return ("doi.conflict",) if frozenset((x, y)) in banned_ids else ()

        result = cluster(
            ids, list(decisions.values()), forbidden, tie_keys={ids[i]: content[i] for i in range(6)}
        )
        back = {ids[i]: content[i] for i in range(6)}
        for c in result.clusters:
            for i, first in enumerate(c.members):
                for second in c.members[i + 1 :]:
                    assert frozenset((first, second)) not in banned_ids
        return {(frozenset(back[m] for m in c.members), c.cls.value) for c in result.clusters}

    plain = [f"r{i}" for i in range(6)]
    shuffled = [f"r{relabel[i]}" for i in range(6)]
    assert solve(plain) == solve(shuffled)


def test_cluster_class_comes_from_the_edges_that_formed_it() -> None:
    decisions = [
        _edge("A", "B", "confirmed", 42312),
        _edge("B", "C", "confirmed", 42312),
        _edge("A", "C", "probable", 42312),
    ]
    result = cluster(["A", "B", "C"], decisions, lambda x, y: ())
    (c,) = result.clusters
    assert c.cls is DuplicateClass.CONFIRMED
    assert [(e.a, e.b) for e in c.edges] == [("A", "B"), ("B", "C")]
    assert [(e.a, e.b) for e in c.redundant_edges] == [("A", "C")]


def test_identifier_chain_with_redundant_metadata_edge_is_confirmed() -> None:
    au = "author = {Doe, Jane}, journal = {Journal of Foo}, year = {2020}, volume = {3}, pages = {1--20}"
    text = (
        f"@article{{A, title = {{Robust widget estimation}}, {au}, doi = {{10.1000/x}}}}\n"
        f"@article{{B, title = {{Robust widget estimation}}, {au}, doi = {{10.1000/x}}, eprint = {{2101.00001}}, "
        f"archivePrefix = {{arXiv}}}}\n"
        f"@article{{C, title = {{Robust widget estimation}}, {au}, eprint = {{2101.00001}}, archivePrefix = {{arXiv}}}}\n"
    )
    result, _ = run(text)
    assert [g.cls for g in result.groups] == [DuplicateClass.CONFIRMED]
    assert result.migration_map is not None
    assert {m.cls for m in result.migration_map.migrations} == {DuplicateClass.CONFIRMED}
