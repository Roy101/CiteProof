"""The worked examples of VERIFICATION_PROTOCOL.md section 18 (live observations recorded in docs/research
01, 02, 03, 04 and 11) reproduce weight by weight.

These are the "Marple SBMV-style cases": a title-and-authors match that SBMV and the hard
constraints reject (NeurIPS 2017 vs the 2025 Crossref re-deposits), a fabricated reference whose
search hits all fail validation, and a journal entry accepted with full support."""

from __future__ import annotations

from functools import cache

import pytest

from citeproof.adapters.data import read_text
from citeproof.core.matching.constraints import (
    SBMV_VALIDATION,
    TITLE_FLOOR,
    VERSION_CLASS,
    YEAR_TOLERANCE,
    IdentifierState,
)
from citeproof.core.matching.resolver import (
    Resolution,
    cluster_ids,
    clusters_version_related,
    may_stop_search,
    resolve,
    search_phase_needed,
)
from citeproof.core.normalize.venues import VenueIndex, parse_aliases
from citeproof.model import (
    BibRecord,
    Candidate,
    MatchDecision,
    MatchResult,
    ProviderRecord,
    RetrievalMode,
    TriState,
    WorkKind,
)
from tests.unit.matching.builders import CFG, candidate, doi_id, entry, provider_record, view

VASWANI_BIB = (
    "Vaswani, Ashish and Shazeer, Noam and Parmar, Niki and Uszkoreit, Jakob and Jones, Llion "
    "and Gomez, Aidan N. and Kaiser, {\\L}ukasz and Polosukhin, Illia"
)
VASWANI = (
    "Ashish Vaswani; Noam Shazeer; Niki Parmar; Jakob Uszkoreit; Llion Jones; Aidan N. Gomez; "
    "Lukasz Kaiser; Illia Polosukhin"
)


@cache
def aliases() -> VenueIndex:
    return VenueIndex.build(parse_aliases(read_text("venues/aliases.toml"), "aliases.toml"))


def by_id(res: Resolution, cid: str) -> MatchResult:
    return next(m for m in res.matches if m.candidate_id == cid)


def weights(m: MatchResult) -> dict[str, int]:
    return {c.field: c.weight for c in m.comparisons}


def constraint(m: MatchResult, cid: str) -> TriState | None:
    return next((c.result for c in m.constraints if c.constraint_id == cid), None)


def sbmv_detail(m: MatchResult) -> str:
    return next(t.detail for t in m.trace if t.step == "sbmv")


# -- 18.1 NeurIPS 2017 and the 2025 Crossref re-deposits -----------------------------------------


def neurips_entry() -> BibRecord:
    return entry(
        {
            "title": "Attention is All you Need",
            "author": VASWANI_BIB,
            "booktitle": "Advances in Neural Information Processing Systems",
            "volume": "30",
            "pages": "5998--6008",
            "year": "2017",
        },
        entry_type="inproceedings",
    )


def redeposit(doi: str) -> ProviderRecord:
    return provider_record(
        "crossref",
        doi,
        title="Attention Is All You Need",
        authors=VASWANI,
        year=2025,
        kind=WorkKind.PREPRINT,
        doi=doi,
        provider_type="posted-content",
    )


REDEPOSITS = ("10.65215/pc26a033", "10.65215/ysbyhc05", "10.65215/2q58a426")


def openalex_attention() -> ProviderRecord:
    return provider_record(
        "openalex",
        "W2626778328",
        title="Attention is All you Need",
        authors=VASWANI,
        year=2017,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        doi="10.48550/arxiv.1706.03762",
        container="Neural Information Processing Systems",
    )


def test_18_1_redeposits_are_non_match_but_block_no_candidate() -> None:
    rec = neurips_entry()
    ev = view(rec, WorkKind.PROCEEDINGS_ARTICLE)
    cands = [candidate(rec, redeposit(d)) for d in REDEPOSITS]
    res = resolve(ev, rec.record_id, cands, CFG)
    assert len(res.matches) == 3
    for m in res.matches:
        assert weights(m) == {
            "identifier": 0,
            "title": 10814,
            "authors": 9731,
            "year": -4824,
            "venue": 0,
            "pages": 0,
        }
        assert m.total_weight == 15721 >= CFG.upper  # the trap: weight alone says MATCH
        assert constraint(m, YEAR_TOLERANCE) is TriState.FALSE
        assert constraint(m, VERSION_CLASS) is TriState.FALSE
        assert constraint(m, SBMV_VALIDATION) is TriState.FALSE
        assert "similarity=0.285714" in sbmv_detail(m)
        assert "support=2" in sbmv_detail(m) and "R_eff=3" in sbmv_detail(m)
        assert m.decision is MatchDecision.NON_MATCH
        assert m.total_weight >= CFG.lower  # still blocks search.no_candidate
    # three different clusters, but no MATCH: no ambiguity
    assert len({m.work_cluster_id for m in res.matches}) == 3
    assert not res.ambiguous
    assert res.best_rule == "best_non_match"
    assert not may_stop_search(res)


def test_18_1_openalex_match_and_early_stop() -> None:
    rec = neurips_entry()
    ev = view(rec, WorkKind.PROCEEDINGS_ARTICLE)
    cands = [candidate(rec, redeposit(d)) for d in REDEPOSITS] + [candidate(rec, openalex_attention())]
    res = resolve(ev, rec.record_id, cands, CFG, venue_index=aliases())
    oa = by_id(res, "openalex:W2626778328")
    assert weights(oa) == {
        "identifier": 0,
        "title": 10814,
        "authors": 9731,
        "year": 4087,
        "venue": 4907,
        "pages": 0,
    }
    assert oa.total_weight == 29539
    assert all(c.result is TriState.TRUE for c in oa.constraints)
    assert "similarity=0.571429" in sbmv_detail(oa)
    assert "support=4" in sbmv_detail(oa) and "R_eff=3" in sbmv_detail(oa)
    assert oa.decision is MatchDecision.MATCH
    assert oa.work_cluster_id == "arxiv:1706.03762"
    assert res.best is not None and res.best.result.candidate_id == "openalex:W2626778328"
    assert not res.ambiguous
    assert may_stop_search(res)  # container in the support, no competitor: DBLP not consulted
    # every re-deposit is an alternative (weight >= lower), none is the best
    assert {a.candidate_id for a in res.alternatives} == {f"crossref:{d}" for d in REDEPOSITS}


def test_18_1_variant_dblp_nips_match_corr_not_a_competitor() -> None:
    rec = neurips_entry()
    ev = view(rec, WorkKind.PROCEEDINGS_ARTICLE)
    nips = provider_record(
        "dblp",
        "conf/nips/VaswaniSPUJGKP17",
        title="Attention is All you Need.",
        authors=VASWANI,
        year=2017,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        dblp="conf/nips/VaswaniSPUJGKP17",
        container="NIPS",
        pages="5998-6008",
    )
    corr = provider_record(
        "dblp",
        "journals/corr/VaswaniSPUJGKP17",
        title="Attention Is All You Need.",
        authors=VASWANI,
        year=2017,
        kind=WorkKind.PREPRINT,
        dblp="journals/corr/VaswaniSPUJGKP17",
        doi="10.48550/arxiv.1706.03762",
        container="CoRR",
        volume="abs/1706.03762",
    )
    cands = [candidate(rec, redeposit(d)) for d in REDEPOSITS] + [candidate(rec, nips), candidate(rec, corr)]
    res = resolve(ev, rec.record_id, cands, CFG, venue_index=aliases())
    m_nips = by_id(res, "dblp:conf/nips/VaswaniSPUJGKP17")
    assert weights(m_nips) == {
        "identifier": 0,
        "title": 10814,
        "authors": 9731,
        "year": 4087,
        "venue": 4907,
        "pages": 12773,
    }
    assert m_nips.total_weight == 42312
    assert m_nips.decision is MatchDecision.MATCH
    m_corr = by_id(res, "dblp:journals/corr/VaswaniSPUJGKP17")
    assert constraint(m_corr, VERSION_CLASS) is TriState.FALSE
    assert m_corr.decision is MatchDecision.POSSIBLE
    assert m_corr.work_cluster_id == "arxiv:1706.03762"
    assert res.version_related(m_nips.work_cluster_id, m_corr.work_cluster_id)
    assert res.best is not None and res.best.result is m_nips
    assert not res.ambiguous and res.competitors == ()


# -- 18.2 An arXiv DOI that Crossref does not know ----------------------------------------------


def test_18_2_arxiv_doi_validated_identifier_match() -> None:
    rec = entry(
        {
            "title": "Attention Is All You Need",
            "author": VASWANI_BIB,
            "year": "2017",
            "eprint": "1706.03762",
            "archiveprefix": "arXiv",
            "doi": "10.48550/arXiv.1706.03762",
        },
        entry_type="misc",
    )
    ev = view(rec, WorkKind.PREPRINT)
    assert ev.dois == ("10.48550/arxiv.1706.03762",)
    assert ev.arxiv == "1706.03762"
    dc = provider_record(
        "datacite",
        "10.48550/arxiv.1706.03762",
        title="Attention Is All You Need",
        authors=VASWANI,
        year=2017,
        years=(2017, 2023),
        kind=WorkKind.PREPRINT,
        doi="10.48550/arxiv.1706.03762",
    )
    cand = candidate(
        rec, dc, retrieval=RetrievalMode.IDENTIFIER_LOOKUP, lookup=doi_id("10.48550/arxiv.1706.03762")
    )
    res = resolve(ev, rec.record_id, [cand], CFG)
    m = res.matches[0]
    assert weights(m) == {
        "identifier": 19858,
        "title": 10814,
        "authors": 9731,
        "year": 4087,
        "venue": 0,
        "pages": 0,
    }
    assert m.total_weight == 44490
    assert m.decision is MatchDecision.MATCH
    assert res.validated_identifier_match
    assert not search_phase_needed(res)
    assert dict(res.identifier_states)["arxiv:1706.03762"] is IdentifierState.VALIDATED


# -- 18.3 Wakefield 1998 ---------------------------------------------------------------------------


def test_18_3_wakefield_stamp_removed_and_full_weight() -> None:
    rec = entry(
        {
            "author": "Wakefield, A. J. and Murch, S. H. and Anthony, A. and others",
            "title": (
                "Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive "
                "developmental disorder in children"
            ),
            "journal": "The Lancet",
            "volume": "351",
            "number": "9103",
            "pages": "637--641",
            "year": "1998",
            "doi": "10.1016/S0140-6736(97)11096-0",
        }
    )
    ev = view(rec, WorkKind.JOURNAL_ARTICLE)
    assert ev.dois == ("10.1016/s0140-6736(97)11096-0",)
    cr = provider_record(
        "crossref",
        "10.1016/s0140-6736(97)11096-0",
        title=(
            "RETRACTED: Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive "
            "developmental disorder in children"
        ),
        authors="AJ Wakefield; SH Murch; A Anthony; J Linnell; DM Casson; M Malik; M Berelowitz",
        year=1998,
        doi="10.1016/s0140-6736(97)11096-0",
        container="The Lancet",
        volume="351",
        issue="9103",
        pages="637-641",
    )
    cand = candidate(
        rec, cr, retrieval=RetrievalMode.IDENTIFIER_LOOKUP, lookup=doi_id("10.1016/s0140-6736(97)11096-0")
    )
    res = resolve(ev, rec.record_id, [cand], CFG)
    m = res.matches[0]
    assert m.total_weight == 19858 + 10814 + 9731 + 4087 + 4907 + 12773 == 62170
    assert next(c for c in m.comparisons if c.field == "title").level == "exact"
    assert m.decision is MatchDecision.MATCH and res.validated_identifier_match


# -- 18.4 A fabricated reference -----------------------------------------------------------------


def test_18_4_fabricated_reference_has_no_candidate_at_lower() -> None:
    rec = entry(
        {
            "author": "Smith, J. and Lee, K.",
            "title": "Neural reference verification with contrastive graph priors",
            "journal": "Journal of Machine Learning Research",
            "volume": "23",
            "pages": "1--34",
            "year": "2022",
        }
    )
    ev = view(rec, WorkKind.JOURNAL_ARTICLE)
    component = provider_record(
        "crossref",
        "10.1021/acs.jcim.6c01926.s001",
        title="Supporting information",
        kind=WorkKind.OTHER,
        doi="10.1021/acs.jcim.6c01926.s001",
        flags=("fragment_or_container",),
        provider_type="component",
    )
    molecular = provider_record(
        "crossref",
        "10.1038/s42256-022-00447-x",
        title="Molecular contrastive learning of representations via graph neural networks",
        authors="Yuyang Wang; Jianren Wang; Zhonglin Cao; Amir Barati Farimani",
        year=2022,
        doi="10.1038/s42256-022-00447-x",
        container="Nature Machine Intelligence",
        volume="4",
        pages="279-287",
    )
    proceedings = provider_record(
        "crossref",
        "10.1145/3523150.3523172",
        title="A graph neural network approach to citation recommendation",
        authors="Wei Zhang; Hui Li",
        year=2022,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        doi="10.1145/3523150.3523172",
        container="Proceedings of the 2022 International Conference on Data Science",
    )
    cands = [candidate(rec, p) for p in (component, molecular, proceedings)]
    res = resolve(ev, rec.record_id, cands, CFG)
    m = by_id(res, "crossref:10.1038/s42256-022-00447-x")
    w = weights(m)
    assert next(c for c in m.comparisons if c.field == "title").score == pytest.approx(0.463, abs=0.002)
    assert w["year"] + w["title"] + w["authors"] + w["venue"] == -10322
    frag = by_id(res, "crossref:10.1021/acs.jcim.6c01926.s001")
    assert constraint(frag, "kind.compatible@1") is TriState.FALSE
    assert all(x.total_weight < CFG.lower for x in res.matches)
    assert all(x.decision is MatchDecision.NON_MATCH for x in res.matches)
    assert res.best is None and res.alternatives == ()


# -- 18.5 Faster R-CNN ---------------------------------------------------------------------------

FRCNN_TITLE = "Faster R-CNN: Towards Real-Time Object Detection with Region Proposal Networks"
FRCNN_AUTHORS = "Shaoqing Ren; Kaiming He; Ross B. Girshick; Jian Sun"


def frcnn_candidates(rec: BibRecord) -> list[Candidate]:
    tpami = provider_record(
        "crossref",
        "10.1109/tpami.2016.2577031",
        title=FRCNN_TITLE,
        authors=FRCNN_AUTHORS,
        year=2017,
        years=(2016, 2017),
        doi="10.1109/tpami.2016.2577031",
        container="IEEE Transactions on Pattern Analysis and Machine Intelligence",
        volume="39",
        issue="6",
        pages="1137-1149",
    )
    nips = provider_record(
        "dblp",
        "conf/nips/RenHGS15",
        title=FRCNN_TITLE + ".",
        authors=FRCNN_AUTHORS,
        year=2015,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        dblp="conf/nips/RenHGS15",
        container="NIPS",
        pages="91-99",
    )
    corr = provider_record(
        "dblp",
        "journals/corr/RenHG015",
        title=FRCNN_TITLE + ".",
        authors=FRCNN_AUTHORS,
        year=2015,
        kind=WorkKind.PREPRINT,
        dblp="journals/corr/RenHG015",
        doi="10.48550/arxiv.1506.01497",
        container="CoRR",
    )
    return [candidate(rec, p) for p in (tpami, nips, corr)]


def test_18_5_full_journal_entry_matches_tpami_and_stops() -> None:
    rec = entry(
        {
            "title": FRCNN_TITLE,
            "author": "Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian",
            "journal": "IEEE Transactions on Pattern Analysis and Machine Intelligence",
            "volume": "39",
            "number": "6",
            "pages": "1137--1149",
            "year": "2017",
        }
    )
    ev = view(rec, WorkKind.JOURNAL_ARTICLE)
    res = resolve(ev, rec.record_id, frcnn_candidates(rec)[:1], CFG)
    m = res.matches[0]
    assert m.total_weight == 10814 + 9731 + 4087 + 4907 + 12773 == 42312
    assert m.decision is MatchDecision.MATCH
    assert may_stop_search(res)
    # an entry year of 2016 (the online year) is also distance 0
    rec16 = entry({**{f.name: f.value or "" for f in rec.fields.values()}, "year": "2016"})
    res16 = resolve(view(rec16, WorkKind.JOURNAL_ARTICLE), rec16.record_id, frcnn_candidates(rec16)[:1], CFG)
    assert weights(res16.matches[0])["year"] == 4087


def test_18_5_title_and_authors_only_is_ambiguous() -> None:
    rec = entry(
        {
            "title": FRCNN_TITLE,
            "author": "Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian",
        }
    )
    ev = view(rec, WorkKind.JOURNAL_ARTICLE)
    res = resolve(ev, rec.record_id, frcnn_candidates(rec), CFG, venue_index=aliases())
    for m in res.matches:
        assert m.total_weight == 10814 + 9731 == 20545
    corr = by_id(res, "dblp:journals/corr/RenHG015")
    assert corr.decision is MatchDecision.POSSIBLE
    assert constraint(corr, VERSION_CLASS) is TriState.FALSE
    tpami = by_id(res, "crossref:10.1109/tpami.2016.2577031")
    nips = by_id(res, "dblp:conf/nips/RenHGS15")
    assert tpami.decision is MatchDecision.MATCH and nips.decision is MatchDecision.MATCH
    assert not res.version_related(tpami.work_cluster_id, nips.work_cluster_id)
    assert res.version_related(nips.work_cluster_id, corr.work_cluster_id)
    assert res.version_related(tpami.work_cluster_id, corr.work_cluster_id)
    assert res.ambiguous and res.margin == 0
    assert not may_stop_search(res)  # no version-specific support


def test_18_5_journal_resolves_the_ambiguity() -> None:
    rec = entry(
        {
            "title": FRCNN_TITLE,
            "author": "Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian",
            "journal": "IEEE Transactions on Pattern Analysis and Machine Intelligence",
        }
    )
    ev = view(rec, WorkKind.JOURNAL_ARTICLE)
    res = resolve(ev, rec.record_id, frcnn_candidates(rec), CFG, venue_index=aliases())
    tpami = by_id(res, "crossref:10.1109/tpami.2016.2577031")
    nips = by_id(res, "dblp:conf/nips/RenHGS15")
    assert weights(tpami)["venue"] - weights(nips)["venue"] == 6200
    assert res.best is not None and res.best.result is tpami
    assert not res.ambiguous


# -- 18.6 A hybrid reference -----------------------------------------------------------------------


def test_18_6_hybrid_neither_candidate_matches() -> None:
    rec = entry(
        {
            "title": "Deep Residual Learning for Image Recognition",
            "author": "Krizhevsky, Alex and Sutskever, Ilya and Hinton, Geoffrey E.",
            "booktitle": "Advances in Neural Information Processing Systems",
            "year": "2012",
        },
        entry_type="inproceedings",
    )
    ev = view(rec, WorkKind.PROCEEDINGS_ARTICLE)
    x = provider_record(
        "crossref",
        "10.1109/cvpr.2016.90",
        title="Deep Residual Learning for Image Recognition",
        authors="Kaiming He; Xiangyu Zhang; Shaoqing Ren; Jian Sun",
        year=2016,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        doi="10.1109/cvpr.2016.90",
        container="2016 IEEE Conference on Computer Vision and Pattern Recognition (CVPR)",
    )
    y = provider_record(
        "dblp",
        "conf/nips/KrizhevskySH12",
        title="ImageNet Classification with Deep Convolutional Neural Networks.",
        authors="Alex Krizhevsky; Ilya Sutskever; Geoffrey E. Hinton",
        year=2012,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        dblp="conf/nips/KrizhevskySH12",
        container="Advances in Neural Information Processing Systems",
    )
    res = resolve(ev, rec.record_id, [candidate(rec, x), candidate(rec, y)], CFG)
    mx = by_id(res, "crossref:10.1109/cvpr.2016.90")
    my = by_id(res, "dblp:conf/nips/KrizhevskySH12")
    assert weights(mx)["title"] == 10814 and weights(mx)["authors"] == -6490
    assert constraint(mx, YEAR_TOLERANCE) is TriState.FALSE
    assert my.total_weight == -6626 + 9731 + 4087 + 4907 == 12099
    assert constraint(my, TITLE_FLOOR) is TriState.FALSE
    assert mx.decision is MatchDecision.NON_MATCH and my.decision is MatchDecision.NON_MATCH


# -- 18.7 Two identifiers that disagree ----------------------------------------------------------


def test_18_7_two_identifiers_resolve_to_unrelated_clusters() -> None:
    rec = entry(
        {
            "title": "Deep Residual Learning for Image Recognition",
            "author": "He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian",
            "booktitle": "CVPR",
            "year": "2016",
            "doi": "10.1109/CVPR.2016.90",
            "eprint": "1603.05027",
            "archiveprefix": "arXiv",
        },
        entry_type="inproceedings",
    )
    ev = view(rec, WorkKind.PROCEEDINGS_ARTICLE)
    resnet = provider_record(
        "crossref",
        "10.1109/cvpr.2016.90",
        title="Deep Residual Learning for Image Recognition",
        authors="Kaiming He; Xiangyu Zhang; Shaoqing Ren; Jian Sun",
        year=2016,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        doi="10.1109/cvpr.2016.90",
        container="2016 IEEE Conference on Computer Vision and Pattern Recognition (CVPR)",
    )
    identity = provider_record(
        "datacite",
        "10.48550/arxiv.1603.05027",
        title="Identity Mappings in Deep Residual Networks",
        authors="Kaiming He; Xiangyu Zhang; Shaoqing Ren; Jian Sun",
        year=2016,
        kind=WorkKind.PREPRINT,
        doi="10.48550/arxiv.1603.05027",
    )
    c1 = candidate(
        rec, resnet, retrieval=RetrievalMode.IDENTIFIER_LOOKUP, lookup=doi_id("10.1109/cvpr.2016.90")
    )
    c2 = candidate(
        rec, identity, retrieval=RetrievalMode.IDENTIFIER_LOOKUP, lookup=doi_id("10.48550/arxiv.1603.05027")
    )
    res = resolve(ev, rec.record_id, [c1, c2], CFG, venue_index=aliases())
    m1, m2 = by_id(res, c1.candidate_id), by_id(res, c2.candidate_id)
    assert m1.decision is MatchDecision.MATCH
    assert next(c for c in m2.comparisons if c.field == "title").score == pytest.approx(0.413793)
    assert constraint(m2, TITLE_FLOOR) is TriState.FALSE  # cap for an id candidate
    assert m2.decision is MatchDecision.POSSIBLE
    ids = cluster_ids([c1, c2])
    assert ids[c1.candidate_id] == "doi:10.1109/cvpr.2016.90"
    assert ids[c2.candidate_id] == "arxiv:1603.05027"
    assert not res.version_related(ids[c1.candidate_id], ids[c2.candidate_id])
    states = dict(res.identifier_states)
    assert states["doi:10.1109/cvpr.2016.90"] is IdentifierState.VALIDATED
    assert states["arxiv:1603.05027"] is IdentifierState.UNVALIDATED


def test_clusters_version_related_is_exported() -> None:
    assert callable(clusters_version_related)
