"""One fixture per case of the SPEC "Duplicate detection" list, plus the classes the SPEC asks the
engine to distinguish (confirmed, probable, related, unrelated)."""

from __future__ import annotations

from rapidfuzz import fuzz

from citeproof.core.duplicates.linkage import (
    EXTENDED_RULE,
    FS_PROBABLE_RULE,
    NOTICE_TITLE_RULE,
    PREPRINT_HEURISTIC_RULE,
    SAME_ARXIV_RULE,
    SAME_ARXIV_VERSION_RULE,
    SAME_DOI_RULE,
)
from citeproof.core.normalize.venues import AbbreviationRow, VenueIndex
from citeproof.model.enums import DuplicateClass, RelatedKind
from tests.unit.duplicates.helpers import group_keys, pair, run

RESNET = """
@inproceedings{he2016deep,
  title = {Deep Residual Learning for Image Recognition},
  author = {He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},
  booktitle = {Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition},
  pages = {770--778},
  year = {2016},
  doi = {10.1109/CVPR.2016.90}
}
"""


def test_identical_keys_same_publication_form_a_group_without_migration() -> None:
    text = RESNET + RESNET.replace("pages = {770--778},", "")
    result, _ = run(text)
    assert group_keys(result) == [("confirmed", ["he2016deep", "he2016deep"])]
    assert result.renames == ()
    assert result.migration_map is None
    assert result.groups[0].key_migrations == ()


def test_identical_keys_on_different_publications_get_a_rename() -> None:
    text = (
        RESNET
        + """
@article{he2016deep,
  title = {Identity Mappings in Deep Residual Networks},
  author = {He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},
  journal = {ECCV},
  year = {2016},
  doi = {10.1007/978-3-319-46493-0_38}
}
@misc{he2016deep_2, title = {Something else entirely}, author = {Roe, Richard}, year = {1999}}
"""
    )
    result, recs = run(text)
    assert result.groups == ()
    assert len(result.renames) == 1
    rename = result.renames[0]
    assert recs[rename.record_id].ordinal == 1
    assert (rename.from_key, rename.to_key) == ("he2016deep", "he2016deep_3")


def test_identical_publication_under_different_keys_without_identifiers() -> None:
    text = """
@article{doe2020a, title = {A Study of Citation Graphs}, author = {Doe, Jane and Roe, Richard},
  journal = {Journal of Informetrics}, year = {2020}, volume = {14}, pages = {101--120}}
@article{doe2020b, title = {A study of citation graphs}, author = {Jane Doe and Richard Roe},
  journal = {Journal of Informetrics}, year = {2020}, volume = {14}, pages = {101--120}}
"""
    result, _ = run(text)
    assert group_keys(result) == [("probable", ["doe2020a", "doe2020b"])]
    assert result.groups[0].pairs[0].rule_ids == (FS_PROBABLE_RULE,)


def test_same_normalized_doi_in_different_forms_is_confirmed() -> None:
    text = (
        RESNET
        + """
@inproceedings{HeZRS16, title = {Deep residual learning for image recognition},
  author = {Kaiming He and others}, booktitle = {CVPR}, year = {2016},
  doi = {https://doi.org/10.1109/cvpr.2016.90}}
"""
    )
    out = pair(text, "he2016deep", "HeZRS16")
    assert out.decision.cls is DuplicateClass.CONFIRMED
    assert out.decision.rule_ids == (SAME_DOI_RULE,)


def test_capitalization_and_punctuation_variants_are_probable() -> None:
    text = """
@article{a1, title = {Graph {N}eural {N}etworks: A Review of Methods and Applications.},
  author = {Zhou, Jie and Cui, Ganqu}, journal = {AI Open}, year = {2020}, pages = {57--81}}
@article{a2, title = {GRAPH NEURAL NETWORKS -- A REVIEW OF METHODS AND APPLICATIONS},
  author = {Zhou, Jie and Cui, Ganqu}, journal = {AI Open}, year = {2020}, pages = {57--81}}
"""
    out = pair(text, "a1", "a2")
    assert out.decision.cls is DuplicateClass.PROBABLE
    title = next(c for c in out.decision.comparisons if c.field == "title")
    assert title.level == "exact"


def test_minor_title_variation_is_probable() -> None:
    text = """
@article{b1, title = {Learning Representations by Back-Propagating Errors},
  author = {Rumelhart, David E. and Hinton, Geoffrey E. and Williams, Ronald J.},
  journal = {Nature}, year = {1986}, volume = {323}, pages = {533--536}}
@article{b2, title = {Learning representation by back-propagating error},
  author = {Rumelhart, David E. and Hinton, Geoffrey E. and Williams, Ronald J.},
  journal = {Nature}, year = {1986}, volume = {323}, pages = {533--536}}
"""
    out = pair(text, "b1", "b2")
    assert out.decision.cls is DuplicateClass.PROBABLE
    title = next(c for c in out.decision.comparisons if c.field == "title")
    assert title.level in ("near", "similar")


def test_abbreviated_and_reformatted_author_names_are_probable() -> None:
    text = """
@article{c1, title = {Long Short-Term Memory}, author = {Hochreiter, Sepp and Schmidhuber, J{\\"u}rgen},
  journal = {Neural Computation}, year = {1997}, volume = {9}, pages = {1735--1780}}
@article{c2, title = {Long short-term memory}, author = {S. Hochreiter and J. Schmidhuber},
  journal = {Neural Computation}, year = {1997}, volume = {9}, pages = {1735--1780}}
"""
    out = pair(text, "c1", "c2")
    assert out.decision.cls is DuplicateClass.PROBABLE
    authors = next(c for c in out.decision.comparisons if c.field == "authors")
    assert authors.level == "all_family"


def test_venue_abbreviation_is_the_same_venue() -> None:
    index = VenueIndex.build(
        [
            AbbreviationRow(
                full="IEEE Transactions on Pattern Analysis and Machine Intelligence",
                abbreviations=("IEEE Trans. Pattern Anal. Mach. Intell.",),
                source="test",
            )
        ]
    )
    text = """
@article{d1, title = {Mask {R-CNN}}, author = {He, Kaiming and Gkioxari, Georgia},
  journal = {IEEE Transactions on Pattern Analysis and Machine Intelligence}, year = {2020}}
@article{d2, title = {Mask R-CNN}, author = {He, K. and Gkioxari, G.},
  journal = {IEEE Trans. Pattern Anal. Mach. Intell.}, year = {2020}}
"""
    with_index = pair(text, "d1", "d2", venue_index=index)
    venue = next(c for c in with_index.decision.comparisons if c.field == "venue")
    assert venue.level == "same"
    assert with_index.decision.cls is DuplicateClass.PROBABLE
    without = pair(text, "d1", "d2")
    assert next(c for c in without.decision.comparisons if c.field == "venue").level == "diff"
    assert (with_index.decision.fs_weight or 0) > (without.decision.fs_weight or 0)


def test_incomplete_metadata_is_still_probable() -> None:
    text = """
@article{e1, title = {Dropout: A Simple Way to Prevent Neural Networks from Overfitting},
  author = {Srivastava, Nitish and Hinton, Geoffrey and Krizhevsky, Alex},
  journal = {Journal of Machine Learning Research}, year = {2014}, volume = {15}, pages = {1929--1958}}
@misc{e2, title = {Dropout: a simple way to prevent neural networks from overfitting},
  author = {Srivastava, N. and Hinton, G. and Krizhevsky, A.}}
"""
    out = pair(text, "e1", "e2")
    assert out.decision.cls is DuplicateClass.PROBABLE
    levels = {c.field: c.level for c in out.decision.comparisons}
    assert levels["year"] == "missing" and levels["venue"] == "missing" and levels["pages"] == "missing"


def test_conflicting_metadata_within_tolerance_is_probable_beyond_it_unrelated() -> None:
    base = """
@article{f1, title = {Generative Adversarial Nets}, author = {Goodfellow, Ian and Pouget-Abadie, Jean},
  journal = {Advances in Neural Information Processing Systems}, year = {2014}, pages = {2672--2680}}
"""
    near = base + base.replace("{f1,", "{f2,").replace("2014", "2015").replace("2672--2680", "2672--2681")
    out = pair(near, "f1", "f2")
    assert out.decision.cls is DuplicateClass.PROBABLE
    far = base + base.replace("{f1,", "{f2,").replace("2014", "2019")
    out_far = pair(far, "f1", "f2")
    assert out_far.decision.cls is DuplicateClass.UNRELATED
    assert out_far.decision.cannot_links == ("year.gap",)


def test_preprint_and_published_version_are_related_not_merged() -> None:
    text = (
        RESNET
        + """
@article{He2015resnet, title = {Deep Residual Learning for Image Recognition},
  author = {He, K. and Zhang, X. and Ren, S. and Sun, J.},
  journal = {arXiv preprint arXiv:1512.03385}, year = {2015},
  eprint = {1512.03385}, archivePrefix = {arXiv}}
"""
    )
    out = pair(text, "he2016deep", "He2015resnet")
    assert out.decision.cls is DuplicateClass.RELATED
    assert out.decision.related_kind is RelatedKind.PREPRINT_OF
    assert out.decision.rule_ids == (PREPRINT_HEURISTIC_RULE,)
    result, recs = run(text)
    assert result.groups == ()
    (link,) = result.related
    source = link.a if link.direction == "a_to_b" else link.b
    assert recs[source].key == "He2015resnet"


def test_published_entry_with_the_preprint_eprint_is_related_and_same_kind_is_confirmed() -> None:
    text = """
@inproceedings{pub, title = {Attention Is All You Need}, author = {Vaswani, Ashish},
  booktitle = {NeurIPS}, year = {2017}, eprint = {1706.03762}, archivePrefix = {arXiv}}
@misc{pre, title = {Attention is all you need (v5)}, author = {Vaswani, A.},
  year = {2017}, eprint = {1706.03762v5}, archivePrefix = {arXiv}}
@misc{pre2, title = {Attention is all you need}, author = {Ashish Vaswani},
  year = {2017}, howpublished = {arXiv:1706.03762}, eprint = {1706.03762v1}, archivePrefix = {arXiv}}
"""
    out = pair(text, "pub", "pre")
    assert out.decision.cls is DuplicateClass.RELATED
    assert out.decision.rule_ids == (SAME_ARXIV_VERSION_RULE,)
    same = pair(text, "pre", "pre2")
    assert same.decision.cls is DuplicateClass.CONFIRMED
    assert same.decision.rule_ids == (SAME_ARXIV_RULE,)


def test_conference_and_extended_journal_version_are_related() -> None:
    text = """
@inproceedings{ren2015faster,
  title = {Faster {R-CNN}: Towards Real-Time Object Detection with Region Proposal Networks},
  author = {Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian},
  booktitle = {Advances in Neural Information Processing Systems}, pages = {91--99}, year = {2015}}
@article{ren2017faster,
  title = {Faster {R-CNN}: Towards Real-Time Object Detection with Region Proposal Networks},
  author = {Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian},
  journal = {IEEE Transactions on Pattern Analysis and Machine Intelligence},
  volume = {39}, number = {6}, pages = {1137--1149}, year = {2017}, doi = {10.1109/TPAMI.2016.2577031}}
"""
    out = pair(text, "ren2015faster", "ren2017faster")
    assert out.decision.cls is DuplicateClass.RELATED
    assert out.decision.related_kind is RelatedKind.EXTENDED_VERSION
    assert out.decision.rule_ids == (EXTENDED_RULE,)
    # identical title and authors: the weight alone would have called them duplicates
    assert (out.decision.fs_weight or 0) >= 12000
    result, recs = run(text)
    assert result.groups == ()
    (link,) = result.related
    source = link.a if link.direction == "a_to_b" else link.b
    assert recs[source].key == "ren2015faster"


def test_extended_version_marker_in_the_title() -> None:
    text = """
@misc{x1, title = {Scalable Graph Partitioning}, author = {Doe, Jane}, year = {2021}}
@misc{x2, title = {Scalable Graph Partitioning (Extended Version)}, author = {Doe, Jane}, year = {2021}}
"""
    assert (
        fuzz.token_set_ratio("scalable graph partitioning", "scalable graph partitioning extended version")
        == 100
    )
    out = pair(text, "x1", "x2")
    assert out.decision.cls is DuplicateClass.RELATED
    assert out.decision.related_kind is RelatedKind.EXTENDED_VERSION


def test_erratum_is_never_merged_with_its_article() -> None:
    text = """
@article{k1, title = {ImageNet Classification with Deep Convolutional Neural Networks},
  author = {Krizhevsky, Alex and Sutskever, Ilya and Hinton, Geoffrey E.},
  journal = {Communications of the ACM}, year = {2017}}
@article{k2, title = {ImageNet Classification with Deep Convolutional Neural Networks: Erratum},
  author = {Krizhevsky, Alex and Sutskever, Ilya and Hinton, Geoffrey E.},
  journal = {Communications of the ACM}, year = {2017}}
@article{k3, title = {Erratum: ImageNet Classification with Deep Convolutional Neural Networks},
  author = {Krizhevsky, Alex and Sutskever, Ilya and Hinton, Geoffrey E.},
  journal = {Communications of the ACM}, year = {2017}}
@article{k4, title = {Retraction Note: ImageNet Classification with Deep Convolutional Neural Networks},
  author = {Krizhevsky, Alex}, journal = {Communications of the ACM}, year = {2018}}
"""
    for other in ("k2", "k3"):
        out = pair(text, "k1", other)
        assert out.decision.cls is DuplicateClass.RELATED, other
        assert out.decision.related_kind is RelatedKind.ERRATUM
        assert out.decision.rule_ids == (NOTICE_TITLE_RULE,)
    retraction = pair(text, "k1", "k4")
    assert retraction.decision.related_kind is RelatedKind.RETRACTION_NOTICE
    result, _ = run(text)
    assert [g for g in result.groups if any(m.key == "k1" for m in g.members)] == []


def test_token_set_style_false_merge_does_not_happen() -> None:
    """``X`` vs ``X: Erratum``: token_set_ratio is 100, the engine still keeps them apart even
    when the rest of the metadata is identical and the erratum marker is not recognised as a
    notice of the other title."""
    text = """
@article{t1, title = {Optimal Transport on Graphs}, author = {Doe, Jane and Roe, Richard},
  journal = {SIAM Review}, year = {2022}, volume = {64}, pages = {1--30}}
@article{t2, title = {Optimal Transport on Graphs: Erratum}, author = {Doe, Jane and Roe, Richard},
  journal = {SIAM Review}, year = {2022}, volume = {64}, pages = {1--30}}
@article{t3, title = {Optimal Transport on Graphs and Hypergraphs: Corrigendum},
  author = {Doe, Jane and Roe, Richard}, journal = {SIAM Review}, year = {2022}, volume = {64}, pages = {1--30}}
"""
    assert fuzz.token_set_ratio("optimal transport on graphs", "optimal transport on graphs erratum") == 100
    result, _ = run(text)
    assert result.groups == ()
    assert pair(text, "t1", "t2").decision.cls is DuplicateClass.RELATED
    assert pair(text, "t1", "t3").decision.cls is not DuplicateClass.PROBABLE
    assert pair(text, "t2", "t3").decision.cls is not DuplicateClass.PROBABLE


def test_same_authors_same_venue_different_titles_are_unrelated() -> None:
    text = """
@inproceedings{p1, title = {Mask R-CNN}, author = {He, Kaiming and Gkioxari, Georgia},
  booktitle = {ICCV}, year = {2017}}
@inproceedings{p2, title = {Focal Loss for Dense Object Detection}, author = {He, Kaiming and Gkioxari, Georgia},
  booktitle = {ICCV}, year = {2017}}
"""
    out = pair(text, "p1", "p2")
    assert (out.decision.fs_weight or 0) >= 12000
    assert out.decision.cls is DuplicateClass.UNRELATED


def test_metadata_twin_with_another_doi_is_an_identifier_conflict() -> None:
    text = (
        RESNET
        + """
@article{bogus, title = {Deep Residual Learning for Image Recognition},
  author = {He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},
  journal = {Journal of Imaginary Results}, year = {2016}, pages = {770--778}, doi = {10.9999/fake.2016.1}}
"""
    )
    out = pair(text, "he2016deep", "bogus")
    assert out.decision.cls is DuplicateClass.UNRELATED
    assert out.decision.cannot_links == ("doi.conflict",)
    assert out.decision.diagnostics == ("identifier-conflict",)
    result, _ = run(text)
    assert [(p.a, p.b) for p in result.near_duplicates] == [(out.decision.a, out.decision.b)]
