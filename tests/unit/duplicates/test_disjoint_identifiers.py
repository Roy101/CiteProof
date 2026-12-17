"""Entries whose identifiers are of different kinds and share none (an arXiv id on one side, a
publisher DOI on the other) are never grouped as duplicates, not even through a third entry
without identifiers. Minimised from benchmark items where such pairs were merged although the
two entries are a preprint and a different (or wrongly attributed) published record."""

from __future__ import annotations

from citeproof.core.duplicates.linkage import ID_DISJOINT, IDENTIFIER_CONFLICT
from citeproof.model.enums import DuplicateClass
from tests.unit.duplicates.helpers import group_keys, pair, run

# Three copies of one arXiv preprint: one with its arXiv DataCite DOI, one with a publisher DOI
# of an unrelated paper, one without identifiers.
BRIDGED = r"""
@misc{aky5,
  author = {Songdechakraiwut, Tananun and Krause, Bryan M. and Banks, Matthew I. and Nourski, Kirill V. and {Van Veen}, Barry D.},
  title = {Fast Topological Clustering with Wasserstein Distance},
  publisher = {arXiv}, year = {2021}, doi = {10.48550/arxiv.2112.00101}}
@misc{cd37,
  author = {Songdechakraiwut, Tananun and Krause, Bryan M. and Banks, Matthew I. and Nourski, Kirill V. and {Van Veen}, Barry D.},
  title = {Fast Topological Clustering with Wasserstein Distance},
  publisher = {arXiv}, year = {2021}, doi = {10.1016/j.physletb.2016.06.021}}
@misc{kd2w,
  author = {Songdechakraiwut, Tananun and Krause, Bryan M. and Banks, Matthew I. and Nourski, Kirill V. and {Van Veen}, Barry D.},
  title = {Fast Topological Clustering with Wasserstein Distance},
  publisher = {arXiv}, year = {2021}}
"""

PAIR = r"""
@misc{da4p,
  author = {Chen, Siyu and Wu, Beining and Lu, Miao and Yang, Zhuoran and Wang, Tianhao},
  title = {Can Neural Networks Achieve Optimal Computational-statistical Tradeoff? An Analysis on Single-Index Model},
  publisher = {arXiv}, year = {2026}, doi = {10.1038/nature13954}}
@misc{z3mx,
  author = {Chen, Siyu and Wu, Beining and Lu, Miao and Yang, Zhuoran and Wang, Tianhao},
  title = {Can Neural Networks Achieve Optimal Computational-statistical Tradeoff? An Analysis on Single-Index Model},
  publisher = {arXiv}, year = {2026}, doi = {10.48550/arxiv.2606.15219}}
"""


def test_arxiv_id_and_publisher_doi_are_a_cannot_link() -> None:
    d = pair(PAIR, "da4p", "z3mx").decision
    assert d.cls is DuplicateClass.UNRELATED
    assert ID_DISJOINT in d.cannot_links
    # the pair is reported as a near duplicate separated by its identifiers (CP-DUP-008)
    assert IDENTIFIER_CONFLICT in d.diagnostics


def test_pair_with_disjoint_identifiers_is_not_grouped() -> None:
    result, _ = run(PAIR)
    assert group_keys(result) == []
    assert len(result.near_duplicates) == 1


def test_entry_without_identifiers_does_not_bridge_disjoint_identifiers() -> None:
    result, recs = run(BRIDGED)
    for g in result.groups:
        keys = {recs[m.record_id].key for m in g.members}
        assert not {"aky5", "cd37"} <= keys
    # the bridging entry matches both equally well: the merge is left undecided, not guessed
    assert group_keys(result) == []
    assert any("left undecided" in r for r in result.refused_merges)


def test_entry_without_identifiers_still_joins_a_single_identified_copy() -> None:
    text = BRIDGED.split("@misc{cd37", 1)[0] + "@misc{kd2w" + BRIDGED.split("@misc{kd2w", 1)[1]
    result, _ = run(text)
    assert group_keys(result) == [("probable", ["aky5", "kd2w"])]
