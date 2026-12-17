"""Constrained clustering: the A(DOI x) - B(no DOI) - C(DOI y) chain is never joined, whatever the
blocks, refusals are logged, and groups attest the all-pairs cannot-link check."""

from __future__ import annotations

import pytest

from citeproof.core.duplicates import engine
from citeproof.core.duplicates.clustering import all_pairs, cluster_records, edge_sort_key
from citeproof.model.duplicates import DuplicateGroup, PairDecision
from citeproof.model.enums import DuplicateClass
from tests.unit.duplicates.helpers import group_keys, run

CHAIN = """
@article{X, title = {Sparse Attention for Long Documents}, author = {Doe, Jane and Roe, Richard},
  journal = {Transactions of the ACL}, year = {2021}, doi = {10.1000/aaa}}
@article{Y, title = {Sparse attention for long documents}, author = {Doe, J. and Roe, R.},
  journal = {Transactions of the ACL}, year = {2021}, pages = {11--29}}
@article{Z, title = {Sparse Attention for Long Documents}, author = {Jane Doe and Richard Roe},
  journal = {Transactions of the ACL}, year = {2021}, pages = {11--29}, doi = {10.1000/bbb}}
"""


def _decision(a: str, b: str, cls: DuplicateClass, weight: int) -> PairDecision:
    return PairDecision.model_validate({"a": a, "b": b, "class": cls, "fs_weight": weight})


def test_chain_with_conflicting_dois_is_never_joined() -> None:
    result, recs = run(CHAIN)
    keys = {r.record_id: r.key for r in recs.values()}
    assert group_keys(result) == [("probable", ["Y", "Z"])]
    group = result.groups[0]
    assert group.cannot_link_checked_all_pairs is True
    assert all(not p.cannot_links for p in group.pairs)
    assert len(group.refused_merges) == 1
    assert "X ~ Y" in group.refused_merges[0] and "doi.conflict" in group.refused_merges[0]
    near = [(keys[p.a], keys[p.b]) for p in result.near_duplicates]
    assert near == [("X", "Z")]


def test_chain_is_not_joined_when_a_and_c_are_in_different_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Blocking never pairs X with Z here; the merge-time check still sees their conflict."""
    real = engine.candidate_pairs

    def without_xz(records):  # type: ignore[no-untyped-def]
        pairs = real(records)
        keys = [r.key for r in records]
        return tuple(p for p in pairs if {keys[p[0]], keys[p[1]]} != {"X", "Z"})

    monkeypatch.setattr(engine, "candidate_pairs", without_xz)
    result, _ = run(CHAIN)
    assert group_keys(result) == [("probable", ["Y", "Z"])]
    assert result.groups[0].refused_merges


def test_clustering_refuses_a_merge_through_an_unblocked_pair() -> None:
    decisions = [
        _decision("A", "B", DuplicateClass.PROBABLE, 20000),
        _decision("B", "C", DuplicateClass.PROBABLE, 30000),
    ]

    def forbidden(x: str, y: str) -> tuple[str, ...]:
        return ("doi.conflict",) if {x, y} == {"A", "C"} else ()

    clusters = cluster_records(["A", "B", "C"], decisions, forbidden)
    assert [c.members for c in clusters] == [("B", "C")]
    (refusal,) = clusters[0].refusals
    assert (refusal.a, refusal.b) == ("A", "B")
    assert refusal.violations == (("A", "C", ("doi.conflict",)),)


def test_confirmed_edges_merge_before_probable_ones() -> None:
    decisions = [
        _decision("A", "B", DuplicateClass.PROBABLE, 90000),
        _decision("B", "C", DuplicateClass.CONFIRMED, 1000),
    ]

    def forbidden(x: str, y: str) -> tuple[str, ...]:
        return ("doi.conflict",) if {x, y} == {"A", "C"} else ()

    clusters = cluster_records(["A", "B", "C"], decisions, forbidden)
    assert [(c.members, c.cls) for c in clusters] == [(("B", "C"), DuplicateClass.CONFIRMED)]
    assert sorted(decisions, key=edge_sort_key)[0].cls is DuplicateClass.CONFIRMED


def test_cluster_class_is_probable_when_any_edge_is_probable() -> None:
    decisions = [
        _decision("A", "B", DuplicateClass.CONFIRMED, 1),
        _decision("B", "C", DuplicateClass.PROBABLE, 1),
    ]
    (cluster,) = cluster_records(["A", "B", "C"], decisions, lambda x, y: ())
    assert cluster.members == ("A", "B", "C")
    assert cluster.cls is DuplicateClass.PROBABLE


def test_related_and_unrelated_decisions_are_not_merge_edges() -> None:
    decisions = [
        PairDecision.model_validate({"a": "A", "b": "B", "class": "related", "related_kind": "preprint_of"}),
        _decision("B", "C", DuplicateClass.UNRELATED, 50000),
    ]
    assert cluster_records(["A", "B", "C"], decisions, lambda x, y: ()) == ()


def test_related_pair_blocks_a_transitive_merge() -> None:
    """A preprint and its published version are never put in one group through a third entry."""
    text = """
@inproceedings{pub, title = {Scalable Graph Partitioning}, author = {Doe, Jane and Roe, Richard},
  booktitle = {SODA}, year = {2021}, pages = {1--10}}
@inproceedings{pub2, title = {Scalable graph partitioning}, author = {Doe, J. and Roe, R.},
  booktitle = {SODA}, year = {2021}, pages = {1--10}}
@misc{pre, title = {Scalable Graph Partitioning}, author = {Doe, Jane and Roe, Richard},
  year = {2021}, eprint = {2101.00001}, archivePrefix = {arXiv}}
"""
    result, _ = run(text)
    assert group_keys(result) == [("probable", ["pub", "pub2"])]
    assert {li.kind.value for li in result.related} == {"preprint_of"}
    (link,) = result.related
    assert link.b.startswith("group:") or link.a.startswith("group:")


def test_group_validator_rejects_cannot_link_pairs() -> None:
    from citeproof.model.duplicates import GroupMember

    members = tuple(
        GroupMember(record_id=r, key=r, logical_key=f"key:{r}", raw_text="@misc{}") for r in ("A", "B")
    )
    bad = PairDecision.model_validate(
        {"a": "A", "b": "B", "class": "unrelated", "cannot_links": ("doi.conflict",)}
    )
    with pytest.raises(ValueError, match="cannot-link"):
        DuplicateGroup.model_validate(
            {
                "group_id": DuplicateGroup.compute_id(["A", "B"]),
                "class": "probable",
                "members": members,
                "pairs": (bad,),
                "cannot_link_checked_all_pairs": True,
                "canonical_record_id": "A",
            }
        )


def test_all_pairs() -> None:
    assert all_pairs(["c", "a", "b"]) == (("a", "b"), ("a", "c"), ("b", "c"))
