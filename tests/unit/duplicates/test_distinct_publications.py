"""Pairs that look alike but are distinct publications are never grouped: a shared identifier
contradicted by the metadata, numbered parts, disjoint pages in one volume, different authors
with the same family names, different work kinds, and conference/journal pairs in different
venues."""

from __future__ import annotations

import pytest

from citeproof.core.duplicates.linkage import (
    GIVEN_CONFLICT,
    IDENTIFIER_CONFLICT,
    KIND_CONFLICT,
    PAGES_CONFLICT,
    SHARED_ID_CONFLICT,
    TITLE_NUMBERING,
)
from citeproof.model.enums import DuplicateClass, RelatedKind
from tests.unit.duplicates.helpers import group_keys, pair, run

WRONG_DOI = r"""
@inproceedings{he2016, title = {Deep Residual Learning for Image Recognition}, author = {He, Kaiming},
  booktitle = {CVPR}, year = {2016}, doi = {10.1109/CVPR.2016.90}}
@article{smith, title = {A survey of soil microbiology}, author = {Smith, John},
  journal = {Soil Biol.}, year = {2016}, doi = {https://doi.org/10.1109/cvpr.2016.90}}
@inproceedings{he2016b, title = {Deep residual learning for image recognition}, author = {He, K.},
  booktitle = {CVPR}, year = {2016}, doi = {doi:10.1109/CVPR.2016.90}}
"""


def test_shared_doi_contradicted_by_title_and_authors_is_not_a_duplicate() -> None:
    out = pair(WRONG_DOI, "he2016", "smith")
    d = out.decision
    assert d.cls is DuplicateClass.UNRELATED
    assert d.cannot_links == ("doi.metadata_conflict",)
    assert d.diagnostics == (SHARED_ID_CONFLICT,)


def test_shared_doi_with_agreeing_metadata_stays_confirmed() -> None:
    assert pair(WRONG_DOI, "he2016", "he2016b").decision.cls is DuplicateClass.CONFIRMED


def test_wrong_doi_entry_is_neither_grouped_nor_migrated() -> None:
    result, recs = run(WRONG_DOI, citations={"he2016": 1, "smith": 1, "he2016b": 1})
    assert group_keys(result) == [("confirmed", ["he2016", "he2016b"])]
    assert result.migration_map is not None
    keys = {(m.from_key, m.to_key) for m in result.migration_map.migrations}
    assert all("smith" not in k for k in keys)
    group = result.groups[0]
    assert all(d.field != "journal" for d in group.proposed_diffs)
    near = {(recs[p.a].key, recs[p.b].key) for p in result.near_duplicates}
    assert ("he2016", "smith") in near or ("smith", "he2016") in near


def test_shared_arxiv_id_contradicted_by_metadata_is_not_a_duplicate() -> None:
    text = r"""
@misc{a, title = {Sparse attention for long documents}, author = {Doe, Jane}, year = {2021},
  eprint = {2101.00001}, archivePrefix = {arXiv}}
@misc{b, title = {Protein folding with lattice models}, author = {Park, Min}, year = {2021},
  eprint = {2101.00001}, archivePrefix = {arXiv}}
"""
    d = pair(text, "a", "b").decision
    assert d.cls is DuplicateClass.UNRELATED
    assert d.cannot_links == ("arxiv.metadata_conflict",)


AU = "author = {Doe, Jane and Roe, Richard}, journal = {Journal of Foo}, year = {2020}"


@pytest.mark.parametrize(
    ("t1", "t2", "extra1", "extra2", "veto"),
    [
        ("A theory of widgets, Part I", "A theory of widgets, Part II", "", "", TITLE_NUMBERING),
        ("A theory of widgets: Part 1", "A theory of widgets: Part 2", "", "", TITLE_NUMBERING),
        ("Widget networks in 2D", "Widget networks in 3D", "", "", TITLE_NUMBERING),
        (
            "A theory of widgets and gadgets",
            "A theory of widgets and gadgetry",
            "volume = {3}, pages = {1--20}",
            "volume = {3}, pages = {21--40}",
            PAGES_CONFLICT,
        ),
    ],
)
def test_numbered_parts_and_disjoint_pages_are_vetoed(
    t1: str, t2: str, extra1: str, extra2: str, veto: str
) -> None:
    text = f"@article{{p1, title = {{{t1}}}, {AU}, {extra1}}}\n@article{{p2, title = {{{t2}}}, {AU}, {extra2}}}\n"
    d = pair(text, "p1", "p2").decision
    assert d.cls is DuplicateClass.UNRELATED
    assert veto in d.cannot_links
    result, _ = run(text)
    assert result.groups == ()


def test_overlapping_pages_are_not_vetoed() -> None:
    text = (
        f"@article{{p1, title = {{Robust widget estimation}}, {AU}, volume = {{3}}, pages = {{1--20}}}}\n"
        f"@article{{p2, title = {{Robust widget estimation}}, {AU}, volume = {{3}}, pages = {{1--21}}}}\n"
    )
    assert pair(text, "p1", "p2").decision.cls is DuplicateClass.PROBABLE


def test_conflicting_given_names_are_vetoed() -> None:
    text = r"""
@article{w1, title = {Graph neural networks for traffic prediction}, author = {Zhang, Wei and Li, Na},
  year = {2020}, journal = {IEEE Access}, pages = {100--110}}
@article{w2, title = {Graph neural networks for traffic forecasting}, author = {Zhang, Lei and Li, Jun},
  year = {2020}, journal = {IEEE Access}, pages = {200--210}}
@article{w3, title = {Graph neural networks for traffic prediction}, author = {Zhang, W. and Li, N.},
  year = {2020}, journal = {IEEE Access}, pages = {100--110}}
"""
    d = pair(text, "w1", "w2").decision
    assert d.cls is DuplicateClass.UNRELATED
    assert GIVEN_CONFLICT in d.cannot_links
    assert pair(text, "w1", "w3").decision.cls is DuplicateClass.PROBABLE


KINDS = r"""
@article{pub, title = {Learning sparse widget models}, author = {Doe, Jane}, journal = {J. Widgets},
  year = {2021}}
@phdthesis{thesis, title = {Learning sparse widget models}, author = {Doe, Jane}, school = {MIT}, year = {2021}}
@book{book, title = {Learning sparse widget models}, author = {Doe, Jane}, publisher = {Springer}, year = {2021}}
@techreport{tr, title = {Learning sparse widget models}, author = {Doe, Jane}, institution = {MIT}, year = {2021}}
@incollection{chap, title = {Learning sparse widget models}, author = {Doe, Jane}, booktitle = {Widgets},
  publisher = {Springer}, year = {2021}}
@misc{copy, title = {Learning sparse widget models}, author = {Doe, Jane}, year = {2021}}
"""


@pytest.mark.parametrize("other", ["thesis", "book", "tr", "chap"])
def test_different_work_kinds_are_vetoed(other: str) -> None:
    d = pair(KINDS, "pub", other).decision
    assert d.cls is DuplicateClass.UNRELATED
    assert KIND_CONFLICT in d.cannot_links


def test_different_work_kinds_are_not_grouped_through_an_untyped_copy() -> None:
    result, _ = run(KINDS)
    for group in result.groups:
        kinds = {m.key for m in group.members}
        assert len(kinds - {"copy"}) <= 1


def test_same_year_conference_and_journal_in_different_venues_are_extended_versions() -> None:
    text = r"""
@inproceedings{conf, title = {Fast widget learning}, author = {Doe, Jane and Roe, Richard},
  booktitle = {ICML}, year = {2020}, pages = {5--9}}
@article{jour, title = {Fast widget learning}, author = {Doe, Jane and Roe, Richard},
  journal = {Journal of Machine Learning Research}, year = {2020}, pages = {1--40}}
"""
    out = pair(text, "conf", "jour")
    assert out.decision.cls is DuplicateClass.RELATED
    assert out.decision.related_kind is RelatedKind.EXTENDED_VERSION


def test_identifier_conflict_needs_agreeing_titles() -> None:
    au = "author = {Doe, Jane and Roe, Richard}, journal = {Journal of Foo}, volume = {3}, pages = {1--20}"
    text = (
        f"@article{{A, title = {{Zebra quantum annealing frameworks}}, {au}, year = {{2020}}, doi = {{10.1000/x}}}}\n"
        f"@article{{C, title = {{Annealing frameworks for zebra quantum revisited}}, {au}, year = {{2021}}, "
        f"doi = {{10.1000/y}}}}\n"
        f"@article{{D, title = {{Zebra quantum annealing frameworks}}, {au}, year = {{2020}}, doi = {{10.1000/z}}}}\n"
    )
    assert pair(text, "A", "C").decision.diagnostics == ()
    assert pair(text, "A", "D").decision.diagnostics == (IDENTIFIER_CONFLICT,)
