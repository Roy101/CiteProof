"""One table-driven test per row of the verdict decision table (VERIFICATION_PROTOCOL.md section
7.1), built from the worked examples of section 18, plus the negative cases that must never be
LIKELY_FABRICATED (acceptance criteria)."""

from __future__ import annotations

import pytest

from citeproof.config.models import MatchingConfig, VerdictConfig
from citeproof.core.matching.comparators import FamilyKeys, WorkView
from citeproof.core.normalize.titles import TitleSource, normalize_title
from citeproof.core.verdict.policy import POLICY_RULE, _cannot_link
from citeproof.model import (
    BibRecord,
    DiffBasis,
    DiffOp,
    MatchDecision,
    Outcome,
    ProviderRole,
    RetractionStatus,
    UnavailableReason,
    Verdict,
    VerificationResult,
    WorkKind,
)
from citeproof.model.enums import Confidence, IndependenceGroup
from citeproof.model.fields import Uncertainty
from tests.unit.verdict.builders import Run, arxiv_id, doi_id, entry, provider_record

VASWANI_BIB = (
    "Vaswani, Ashish and Shazeer, Noam and Parmar, Niki and Uszkoreit, Jakob and Jones, Llion "
    "and Gomez, Aidan N. and Kaiser, {\\L}ukasz and Polosukhin, Illia"
)
VASWANI = (
    "Ashish Vaswani; Noam Shazeer; Niki Parmar; Jakob Uszkoreit; Llion Jones; Aidan N. Gomez; "
    "Lukasz Kaiser; Illia Polosukhin"
)
RESNET_TITLE = "Deep Residual Learning for Image Recognition"
RESNET_AUTHORS = "Kaiming He; Xiangyu Zhang; Shaoqing Ren; Jian Sun"
FRCNN_TITLE = "Faster R-CNN: Towards Real-Time Object Detection with Region Proposal Networks"
FRCNN_AUTHORS = "Shaoqing Ren; Kaiming He; Ross B. Girshick; Jian Sun"
FAKE_TITLE = "Neural reference verification with contrastive graph priors"
FAKE_DOI = "10.9999/doesnotexist.xyz"
WAKEFIELD_DOI = "10.1016/s0140-6736(97)11096-0"


def row(result: VerificationResult) -> int:
    step = next(t for t in result.trace if t.rule == POLICY_RULE)
    return int(step.result.split(":")[0].removeprefix("row "))


def codes(result: VerificationResult) -> set[str]:
    return {s.code for s in result.signals}


def resnet(provider: str = "crossref", **kw: object) -> object:
    return provider_record(
        provider,
        "10.1109/cvpr.2016.90",
        title=RESNET_TITLE,
        authors=RESNET_AUTHORS,
        year=2016,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        doi="10.1109/cvpr.2016.90",
        container="2016 IEEE Conference on Computer Vision and Pattern Recognition (CVPR)",
        pages="770-778",
        **kw,  # type: ignore[arg-type]
    )


def fake_entry(doi: str | None = None, *, kind_type: str = "article", **extra: str) -> BibRecord:
    fields = {
        "author": "Smith, J. and Lee, K.",
        "title": FAKE_TITLE,
        "journal": "Journal of Machine Learning Research",
        "volume": "23",
        "pages": "1--34",
        "year": "2022",
        **extra,
    }
    if doi is not None:
        fields["doi"] = doi
    return entry(fields, entry_type=kind_type)


def crossref_noise() -> tuple[object, ...]:
    """The relevance-ranked Crossref noise of section 18.4 (both NON_MATCH below ``lower``)."""
    component = provider_record(
        "crossref",
        "10.1021/acs.jcim.6c01926.s001",
        title="Supporting information",
        kind=WorkKind.OTHER,
        doi="10.1021/acs.jcim.6c01926.s001",
        flags=("fragment_or_container",),
    )
    molecular = provider_record(
        "crossref",
        "10.1038/s42256-022-00447-x",
        title="Molecular contrastive learning of representations via graph neural networks",
        authors="Yuyang Wang; Jianren Wang; Zhonglin Cao; Amir Barati Farimani",
        year=2022,
        doi="10.1038/s42256-022-00447-x",
        container="Nature Machine Intelligence",
    )
    return component, molecular


def fabricated(doi: str | None = FAKE_DOI, openalex: Outcome = Outcome.NOT_FOUND, **kw: object) -> Run:
    run = Run(fake_entry(doi), WorkKind.JOURNAL_ARTICLE)
    if doi is not None:
        run.ra(doi, Outcome.NOT_FOUND)
    run.search("crossref", Outcome.FOUND, *crossref_noise())  # type: ignore[arg-type]
    run.search("openalex", openalex, reason=kw.get("reason", UnavailableReason.TIMEOUT))  # type: ignore[arg-type]
    return run


# -- row 1 -------------------------------------------------------------------------------------


def test_row_1_not_checked_when_every_provider_is_unavailable() -> None:
    run = Run(fake_entry(), WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.UNAVAILABLE, reason=UnavailableReason.RATE_LIMITED)
    run.search("openalex", Outcome.UNAVAILABLE, reason=UnavailableReason.SERVER_ERROR)
    run.search("dblp", Outcome.UNAVAILABLE, reason=UnavailableReason.ANTI_BOT)
    res = run.decide()
    assert res.verdict is Verdict.NOT_CHECKED and row(res) == 1
    assert {c.unavailable_reason for c in res.coverage} == {
        UnavailableReason.RATE_LIMITED,
        UnavailableReason.SERVER_ERROR,
        UnavailableReason.ANTI_BOT,
    }
    assert res.retraction.status is RetractionStatus.NOT_CHECKED


def test_row_1_not_checked_without_any_coverage_row() -> None:
    res = Run(fake_entry(), WorkKind.JOURNAL_ARTICLE).decide()
    assert res.verdict is Verdict.NOT_CHECKED and res.coverage == ()


def test_row_1_privacy_blocked_search_sends_nothing() -> None:
    """Rule A1: no usable title and no identifier: every search is privacy_blocked."""
    run = Run(fake_entry(), WorkKind.JOURNAL_ARTICLE)
    for p in ("crossref", "openalex", "dblp"):
        run.search(p, Outcome.UNAVAILABLE, reason=UnavailableReason.PRIVACY_BLOCKED)
    res = run.decide()
    assert res.verdict is Verdict.NOT_CHECKED
    assert all(c.requests == 0 for c in res.coverage)


# -- row 2 -------------------------------------------------------------------------------------


def test_row_2_identifier_conflict_doi_and_arxiv_resolve_to_unrelated_works() -> None:
    """Section 18.7: the DOI is ResNet, the arXiv id is "Identity mappings ..."."""
    rec = entry(
        {
            "title": RESNET_TITLE,
            "author": "He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian",
            "booktitle": "Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition",
            "year": "2016",
            "doi": "10.1109/CVPR.2016.90",
            "eprint": "1603.05027",
            "archiveprefix": "arXiv",
        },
        entry_type="inproceedings",
    )
    identity = provider_record(
        "datacite",
        "10.48550/arxiv.1603.05027",
        title="Identity Mappings in Deep Residual Networks",
        authors=RESNET_AUTHORS,
        year=2016,
        kind=WorkKind.PREPRINT,
        doi="10.48550/arxiv.1603.05027",
    )
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.ra("10.1109/cvpr.2016.90", Outcome.FOUND)
    run.lookup("crossref", doi_id("10.1109/cvpr.2016.90"), Outcome.FOUND, resnet())  # type: ignore[arg-type]
    run.lookup("datacite", doi_id("10.48550/arxiv.1603.05027"), Outcome.FOUND, identity)
    res = run.decide()
    assert res.verdict is Verdict.IDENTIFIER_CONFLICT and row(res) == 2
    step = next(t for t in res.trace if t.rule == POLICY_RULE)
    assert "title.floor@1 false" in step.detail
    assert {a.candidate_id for a in res.alternatives} | {
        res.best_match.candidate_id if res.best_match else ""
    } >= {
        "crossref:10.1109/cvpr.2016.90",
        "datacite:10.48550/arxiv.1603.05027",
    }
    assert res.field_differences == ()
    assert res.retraction.status is RetractionStatus.NOT_CHECKED


def test_row_2_not_triggered_by_version_related_identifiers() -> None:
    """A journal DOI and its own arXiv preprint (preprint predicate) do not conflict."""
    rec = entry(
        {
            "title": FRCNN_TITLE,
            "author": "Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian",
            "journal": "IEEE Transactions on Pattern Analysis and Machine Intelligence",
            "year": "2017",
            "doi": "10.1109/TPAMI.2016.2577031",
            "eprint": "1506.01497",
            "archiveprefix": "arXiv",
        }
    )
    tpami = provider_record(
        "crossref",
        "10.1109/tpami.2016.2577031",
        title=FRCNN_TITLE,
        authors=FRCNN_AUTHORS,
        year=2017,
        years=(2016, 2017),
        doi="10.1109/tpami.2016.2577031",
        container="IEEE Transactions on Pattern Analysis and Machine Intelligence",
    )
    corr = provider_record(
        "datacite",
        "10.48550/arxiv.1506.01497",
        title=FRCNN_TITLE,
        authors=FRCNN_AUTHORS,
        year=2015,
        kind=WorkKind.PREPRINT,
        doi="10.48550/arxiv.1506.01497",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra("10.1109/tpami.2016.2577031", Outcome.FOUND)
    run.lookup("crossref", doi_id("10.1109/tpami.2016.2577031"), Outcome.FOUND, tpami)
    run.lookup("datacite", doi_id("10.48550/arxiv.1506.01497"), Outcome.FOUND, corr)
    res = run.decide()
    assert res.verdict is Verdict.VERIFIED
    assert res.best_match is not None and res.best_match.candidate_id == "crossref:10.1109/tpami.2016.2577031"


def _cl_view(title: str, year: int, families: tuple[str, ...], kind: WorkKind) -> WorkView:
    key = normalize_title(title, TitleSource.PLAIN).key
    return WorkView(
        work_kind=kind,
        title_keys=(key,),
        years=(year,),
        author_families=tuple(FamilyKeys((f,)) for f in families),
    )


@pytest.mark.parametrize(
    ("a", "b", "reason"),
    [
        # similar titles, a strict-year kind, years further apart than the tolerance
        (
            (RESNET_TITLE, 2010, ("he", "sun"), WorkKind.JOURNAL_ARTICLE),
            (RESNET_TITLE, 2016, ("he", "sun"), WorkKind.JOURNAL_ARTICLE),
            "year.tolerance@1 false (distance=6)",
        ),
        # similar titles and years, no author family in common
        (
            (RESNET_TITLE, 2016, ("he", "sun"), WorkKind.PROCEEDINGS_ARTICLE),
            (RESNET_TITLE, 2016, ("smith", "lee"), WorkKind.PROCEEDINGS_ARTICLE),
            "no shared author family",
        ),
        # far years but neither side is a strict-year kind (a book and a dataset): can link
        (
            (RESNET_TITLE, 2010, ("he",), WorkKind.BOOK),
            (RESNET_TITLE, 2016, ("he",), WorkKind.DATASET),
            None,
        ),
        # the same work by title, year and authors: can link
        (
            (RESNET_TITLE, 2016, ("he", "sun"), WorkKind.JOURNAL_ARTICLE),
            (RESNET_TITLE, 2016, ("sun", "ren"), WorkKind.JOURNAL_ARTICLE),
            None,
        ),
    ],
)
def test_row_2_cannot_link_branches(
    a: tuple[str, int, tuple[str, ...], WorkKind],
    b: tuple[str, int, tuple[str, ...], WorkKind],
    reason: str | None,
) -> None:
    assert _cannot_link(_cl_view(*a), _cl_view(*b), MatchingConfig()) == reason


def test_row_2_not_triggered_by_two_identifiers_of_linkable_works() -> None:
    """Two DOIs resolve to different (non-version) clusters whose records can link (same
    title, year and authors): no IDENTIFIER_CONFLICT."""
    rec = entry(
        {
            "title": RESNET_TITLE,
            "author": "He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian",
            "journal": "Journal of Vision Research",
            "year": "2016",
            "doi": "10.1000/resnet.a",
            "url": "https://doi.org/10.1000/resnet.b",
        }
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    for doi in ("10.1000/resnet.a", "10.1000/resnet.b"):
        run.ra(doi, Outcome.FOUND)
        run.lookup(
            "crossref",
            doi_id(doi),
            Outcome.FOUND,
            provider_record(
                "crossref",
                doi,
                title=RESNET_TITLE,
                authors=RESNET_AUTHORS,
                year=2016,
                doi=doi,
                container="Journal of Vision Research",
            ),
        )
    res = run.decide()
    assert res.verdict is not Verdict.IDENTIFIER_CONFLICT and row(res) != 2


@pytest.mark.parametrize(
    ("fields", "added"),
    [
        # year and container missing: both added from the matched record
        (
            {
                "title": RESNET_TITLE,
                "author": "He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian",
            },
            {
                "booktitle": "2016 IEEE Conference on Computer Vision and Pattern Recognition (CVPR)",
                "pages": "770--778",
                "year": "2016",
            },
        ),
        # title missing (the entry is identified by its DOI): added
        (
            {
                "author": "He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian",
                "year": "2016",
                "booktitle": "Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition",
            },
            {"pages": "770--778", "title": RESNET_TITLE},
        ),
    ],
)
def test_missing_fields_are_correctable_additions(fields: dict[str, str], added: dict[str, str]) -> None:
    rec = entry({**fields, "doi": "10.1109/CVPR.2016.90"}, entry_type="inproceedings")
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.ra("10.1109/cvpr.2016.90", Outcome.FOUND)
    run.lookup("crossref", doi_id("10.1109/cvpr.2016.90"), Outcome.FOUND, resnet())  # type: ignore[arg-type]
    res = run.decide()
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    assert {d.field: d.after for d in res.field_differences if d.op is DiffOp.ADD} == added


# -- row 3 -------------------------------------------------------------------------------------


def _vaswani_entry(doi: str) -> BibRecord:
    return entry(
        {
            "title": "Attention is All you Need",
            "author": VASWANI_BIB,
            "booktitle": "Advances in Neural Information Processing Systems",
            "volume": "30",
            "pages": "5998--6008",
            "year": "2017",
            "doi": doi,
        },
        entry_type="inproceedings",
    )


def test_row_3_id_points_elsewhere_with_search_target() -> None:
    rec = _vaswani_entry("10.1109/CVPR.2016.90")
    nips = provider_record(
        "dblp",
        "conf/nips/VaswaniSPUJGKP17",
        title="Attention is All you Need.",
        authors=VASWANI,
        year=2017,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        dblp="conf/nips/VaswaniSPUJGKP17",
        container="Advances in Neural Information Processing Systems",
        pages="5998-6008",
    )
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.ra("10.1109/cvpr.2016.90", Outcome.FOUND)
    run.lookup("crossref", doi_id("10.1109/cvpr.2016.90"), Outcome.FOUND, resnet())  # type: ignore[arg-type]
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    run.search("dblp", Outcome.FOUND, nips)
    res = run.decide()
    assert res.verdict is Verdict.ID_POINTS_ELSEWHERE and row(res) == 3
    assert "id.resolves_to_other_work" in codes(res)
    assert res.best_match is not None and res.best_match.decision is MatchDecision.MATCH
    assert res.best_match.candidate_id == "dblp:conf/nips/VaswaniSPUJGKP17"
    assert "crossref:10.1109/cvpr.2016.90" in {a.candidate_id for a in res.alternatives}
    # the DBLP target has no DOI of its own registry: the wrong DOI is removed, never autofixed
    (diff,) = res.field_differences
    assert diff.field == "doi" and diff.op is DiffOp.REMOVE and diff.before == "10.1109/CVPR.2016.90"
    assert diff.evidence
    # retraction is checked for the suggested target only (DBLP is no retraction source)
    assert res.retraction.status is RetractionStatus.NOT_CHECKED


def test_row_3_without_search_match_has_no_best() -> None:
    rec = _vaswani_entry("10.1109/CVPR.2016.90")
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.ra("10.1109/cvpr.2016.90", Outcome.FOUND)
    run.lookup("crossref", doi_id("10.1109/cvpr.2016.90"), Outcome.FOUND, resnet())  # type: ignore[arg-type]
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.verdict is Verdict.ID_POINTS_ELSEWHERE
    assert res.best_match is None
    assert res.retraction.status is RetractionStatus.NOT_CHECKED
    assert [d.op for d in res.field_differences] == [DiffOp.REMOVE]


def test_row_3_change_to_target_doi_from_own_registry() -> None:
    rec = fake_entry("10.1109/CVPR.2016.90")
    real = provider_record(
        "crossref",
        "10.5555/jmlr.2022.1",
        title=FAKE_TITLE,
        authors="J. Smith; K. Lee",
        year=2022,
        doi="10.5555/jmlr.2022.1",
        container="Journal of Machine Learning Research",
        volume="23",
        pages="1-34",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra("10.1109/cvpr.2016.90", Outcome.FOUND)
    run.lookup("crossref", doi_id("10.1109/cvpr.2016.90"), Outcome.FOUND, resnet())  # type: ignore[arg-type]
    run.search("crossref", Outcome.FOUND, real)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.verdict is Verdict.ID_POINTS_ELSEWHERE
    (diff,) = res.field_differences
    assert diff.op is DiffOp.CHANGE and diff.after == "10.5555/jmlr.2022.1"
    assert diff.basis is DiffBasis.SEARCH_MATCH
    assert res.retraction.status is RetractionStatus.NONE_FOUND
    assert res.retraction.sources_checked == ("crossref",)


# -- row 4 -------------------------------------------------------------------------------------


def hybrid_run() -> Run:
    """Section 18.6: ResNet's title with AlexNet's authors and venue."""
    rec = entry(
        {
            "title": RESNET_TITLE,
            "author": "Krizhevsky, Alex and Sutskever, Ilya and Hinton, Geoffrey E.",
            "booktitle": "Advances in Neural Information Processing Systems",
            "year": "2012",
        },
        entry_type="inproceedings",
    )
    alexnet = provider_record(
        "crossref",
        "10.1145/3065386",
        title="ImageNet classification with deep convolutional neural networks",
        authors="Alex Krizhevsky; Ilya Sutskever; Geoffrey E. Hinton",
        year=2012,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        doi="10.1145/3065386",
        container="Advances in Neural Information Processing Systems",
    )
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.search("crossref", Outcome.FOUND, resnet(), alexnet)  # type: ignore[arg-type]
    run.search("openalex", Outcome.NOT_FOUND)
    return run


def test_row_4_hybrid_suspected() -> None:
    res = hybrid_run().decide()
    assert res.verdict is Verdict.HYBRID_SUSPECTED and row(res) == 4
    h1 = next(s for s in res.signals if s.code == "hybrid.fields_from_two_works")
    # X is the heavier candidate (candidate order): AlexNet with {A, V}, then ResNet with {T}
    assert h1.detail == (
        "X=crossref:10.1145/3065386 Sx=A,V w=18725; Y=crossref:10.1109/cvpr.2016.90 Sy=T w=10814"
    )
    assert len(h1.evidence) == 2
    assert "hybrid.authors_disjoint_on_exact_title" in codes(res)
    assert res.field_differences == ()
    assert all(m.decision is MatchDecision.NON_MATCH for m in (res.best_match, *res.alternatives) if m)


# -- row 5 -------------------------------------------------------------------------------------


def frcnn_records() -> tuple[object, ...]:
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
    return tpami, nips, corr


def test_row_5_ambiguous_conference_and_journal_version() -> None:
    rec = entry(
        {"title": FRCNN_TITLE, "author": "Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian"}
    )
    tpami, nips, corr = frcnn_records()
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, tpami)  # type: ignore[arg-type]
    run.search("openalex", Outcome.NOT_FOUND)
    run.search("dblp", Outcome.FOUND, nips, corr)  # type: ignore[arg-type]
    res = run.decide()
    assert res.verdict is Verdict.AMBIGUOUS and row(res) == 5
    assert res.field_differences == ()  # rule A3: no corrections
    assert res.retraction.status is RetractionStatus.NOT_CHECKED


# -- rows 6-8 ----------------------------------------------------------------------------------


def wakefield_run(**fields: str) -> Run:
    base = {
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
    base.update(fields)
    cr = provider_record(
        "crossref",
        WAKEFIELD_DOI,
        title=(
            "RETRACTED: Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive "
            "developmental disorder in children"
        ),
        authors="AJ Wakefield; SH Murch; A Anthony; J Linnell; DM Casson; M Malik; M Berelowitz",
        year=1998,
        doi=WAKEFIELD_DOI,
        container="The Lancet",
        volume="351",
        issue="9103",
        pages="637-641",
        publisher="Elsevier BV",
    )
    run = Run(entry(base), WorkKind.JOURNAL_ARTICLE)
    run.ra(WAKEFIELD_DOI, Outcome.FOUND)
    run.lookup("crossref", doi_id(WAKEFIELD_DOI), Outcome.FOUND, cr)
    return run


def test_row_6_verified_by_identifier() -> None:
    res = wakefield_run().decide()
    assert res.verdict is Verdict.VERIFIED and row(res) == 6
    assert res.best_match is not None and res.best_match.decision is MatchDecision.MATCH
    assert res.field_differences == ()
    # publisher is not an expected @article field: no difference (refinement of section 3)
    assert not any(t.step == "difference" for t in res.trace)
    assert res.retraction.status is RetractionStatus.AMBIGUOUS  # stamp only, no notice source
    assert res.retraction.ambiguity == "title_stamp_only"


def test_row_7_verified_with_corrections_tpami_doi_added() -> None:
    """Section 18.5: the full journal entry without a DOI matches TPAMI; the DOI is ADDed."""
    rec = entry(
        {
            "title": FRCNN_TITLE,
            "author": "Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian",
            "journal": "IEEE Transactions on Pattern Analysis and Machine Intelligence",
            "volume": "39",
            "number": "6",
            "pages": "1137--1149",
            "year": "2016",
        }
    )
    tpami, _, _ = frcnn_records()
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, tpami)  # type: ignore[arg-type]
    res = run.decide()
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS and row(res) == 7
    (diff,) = res.field_differences
    assert (diff.field, diff.op, diff.after) == ("doi", DiffOp.ADD, "10.1109/tpami.2016.2577031")
    assert diff.basis is DiffBasis.SEARCH_MATCH and diff.agreeing_lineages == ("crossref",)
    # 2016 is the online year: no year difference (year set {2016, 2017})
    assert not any(d.field == "year" for d in res.field_differences)


def test_row_7_correctable_year_and_pages() -> None:
    res = wakefield_run(year="1999", pages="637--642").decide()
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    by_field = {d.field: d for d in res.field_differences}
    assert by_field["year"].after == "1998" and by_field["year"].basis is DiffBasis.IDENTIFIER_LOOKUP
    assert by_field["pages"].after == "637--641"


def test_row_8_metadata_mismatch_on_identity_field() -> None:
    res = wakefield_run(journal="British Medical Journal").decide()
    assert res.verdict is Verdict.METADATA_MISMATCH and row(res) == 8
    assert any(d.field == "journal" for d in res.field_differences)


def test_row_8_possible_by_identifier_with_identity_difference() -> None:
    """A year far off caps the id candidate at POSSIBLE; the identifier still points at it."""
    res = wakefield_run(year="2004").decide()
    assert res.best_match is not None and res.best_match.decision is MatchDecision.POSSIBLE
    assert res.verdict is Verdict.METADATA_MISMATCH
    year = next(d for d in res.field_differences if d.field == "year")
    assert (year.before, year.after) == ("2004", "1998")


def _survey(entry_title: str) -> VerificationResult:
    rec = entry(
        {
            "title": entry_title,
            "author": "Doe, Jane and Roe, Rick",
            "journal": "Journal of Tests",
            "year": "2020",
            "volume": "3",
            "pages": "1--10",
            "doi": "10.5555/att",
        }
    )
    rec_ = provider_record(
        "crossref",
        "10.5555/att",
        title=entry_title if ":" not in entry_title else entry_title.split(":")[0],
        subtitle="A survey",
        authors="Jane Doe; Rick Roe",
        year=2020,
        doi="10.5555/att",
        container="Journal of Tests",
        volume="3",
        pages="1-10",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra("10.5555/att", Outcome.FOUND)
    run.lookup("crossref", doi_id("10.5555/att"), Outcome.FOUND, rec_)
    return run.decide()


def test_row_7_missing_subtitle_is_correctable() -> None:
    res = _survey("Attention mechanisms for neural machine translation")
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    (diff,) = res.field_differences
    assert diff.field == "title" and diff.op is DiffOp.CHANGE
    assert diff.after == "Attention mechanisms for neural machine translation: A survey"
    assert diff.basis is DiffBasis.IDENTIFIER_LOOKUP


def test_a_subtitle_the_registry_repeats_in_its_title_is_not_joined_twice() -> None:
    full = "Attention mechanisms for neural machine translation: A survey"
    rec = entry(
        {
            "title": full,
            "author": "Doe, Jane and Roe, Rick",
            "journal": "Journal of Tests",
            "year": "2020",
            "volume": "3",
            "pages": "1--10",
            "doi": "10.5555/att",
        }
    )
    rec_ = provider_record(
        "crossref",
        "10.5555/att",
        title=full,
        subtitle="a  SURVEY",
        authors="Jane Doe; Rick Roe",
        year=2020,
        doi="10.5555/att",
        container="Journal of Tests",
        volume="3",
        pages="1-10",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra("10.5555/att", Outcome.FOUND)
    run.lookup("crossref", doi_id("10.5555/att"), Outcome.FOUND, rec_)
    res = run.decide()
    assert res.verdict is Verdict.VERIFIED
    assert res.field_differences == ()


def test_row_8_missing_subtitle_on_a_short_main_title_is_identity_relevant() -> None:
    res = _survey("Attention for translation")
    assert res.verdict is Verdict.METADATA_MISMATCH
    assert [d.field for d in res.field_differences] == ["title"]


# -- row 9 -------------------------------------------------------------------------------------


def test_row_9_unresolved_when_a_relevant_registry_timed_out() -> None:
    res = fabricated(openalex=Outcome.UNAVAILABLE).decide()
    assert res.verdict is Verdict.UNRESOLVED and row(res) == 9
    assert "doi.not_registered" in codes(res)  # reported, but never an accusation


def test_row_9_unresolved_when_the_doi_could_not_be_checked() -> None:
    run = Run(fake_entry(FAKE_DOI), WorkKind.JOURNAL_ARTICLE)
    run.ra(FAKE_DOI, Outcome.UNAVAILABLE, reason=UnavailableReason.SERVER_ERROR)
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.verdict is Verdict.UNRESOLVED
    assert any(t.step == "identifier.check" for t in res.trace)


@pytest.mark.parametrize(
    "reason",
    [
        UnavailableReason.PRIVACY_BLOCKED,
        UnavailableReason.DISABLED,
        UnavailableReason.UNSUPPORTED,
        UnavailableReason.OFFLINE,
        UnavailableReason.RUN_BUDGET_EXHAUSTED,
    ],
)
def test_row_9_identifier_lookup_refused_for_any_reason(reason: UnavailableReason) -> None:
    rec = fake_entry(None, eprint="2201.99999", archiveprefix="arXiv")
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.lookup("datacite", doi_id("10.48550/arxiv.2201.99999"), Outcome.UNAVAILABLE, reason=reason)
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.verdict is Verdict.UNRESOLVED


# -- row 10 ------------------------------------------------------------------------------------


def test_row_10_likely_fabricated_doi_absent_and_search_empty() -> None:
    res = fabricated(openalex=Outcome.NOT_FOUND).decide()
    assert res.verdict is Verdict.LIKELY_FABRICATED and row(res) == 10
    assert codes(res) == {"doi.not_registered", "search.no_candidate"}
    doi_sig = next(s for s in res.signals if s.code == "doi.not_registered")
    assert doi_sig.readings_checked == (FAKE_DOI,)
    assert all(e.provider == "doi_ra" for e in doi_sig.evidence)
    assert res.relevance_table_version == "1.0.0"


def test_row_10_arxiv_id_unknown_to_datacite_and_arxiv() -> None:
    rec = entry(
        {
            "title": FAKE_TITLE,
            "author": "Smith, J. and Lee, K.",
            "year": "2022",
            "eprint": "2201.99999",
            "archiveprefix": "arXiv",
        },
        entry_type="misc",
    )
    run = Run(rec, WorkKind.PREPRINT)
    run.lookup("datacite", doi_id("10.48550/arxiv.2201.99999"), Outcome.NOT_FOUND)
    run.lookup("arxiv", arxiv_id("2201.99999"), Outcome.NOT_FOUND)
    run.search("datacite", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.verdict is Verdict.LIKELY_FABRICATED
    sig = next(s for s in res.signals if s.code == "id.not_registered")
    assert {e.provider for e in sig.evidence} == {"datacite", "arxiv"}


def test_row_9_registered_medra_doi_blocks_fabricated_with_an_absent_arxiv_id() -> None:
    """A DOI doi.org/ra lists (mEDRA, no 1.0 registry) that no registry returned is unchecked:
    the absent arXiv id and the empty searches cannot make the entry LIKELY_FABRICATED."""
    doi = "10.1400/123456"
    rec = entry(
        {
            "title": FAKE_TITLE,
            "author": "Smith, J. and Lee, K.",
            "year": "2022",
            "doi": doi,
            "eprint": "2201.99999",
            "archiveprefix": "arXiv",
        },
        entry_type="misc",
    )
    run = Run(rec, WorkKind.PREPRINT)
    run.ra(doi, Outcome.FOUND, agency="mEDRA")
    run.lookup("openalex", doi_id(doi), Outcome.NOT_FOUND)
    run.lookup("datacite", doi_id("10.48550/arxiv.2201.99999"), Outcome.NOT_FOUND)
    run.lookup("arxiv", arxiv_id("2201.99999"), Outcome.NOT_FOUND)
    run.search("datacite", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.verdict is Verdict.UNRESOLVED and row(res) == 9
    assert "doi.not_registered" not in codes(res)


@pytest.mark.parametrize(
    ("datacite_rule", "arxiv_rule"),
    [
        ("datacite.search_empty@1", None),  # DataCite absence under another rule
        (None, "arxiv.empty_feed@1"),  # arXiv absence under another rule
    ],
)
def test_undocumented_arxiv_absence_is_no_signal(datacite_rule: str | None, arxiv_rule: str | None) -> None:
    """id.not_registered for an arXiv id needs DataCite datacite.404_json@1 AND arXiv
    arxiv.total_results_zero@1; an absence under any other rule is not documented."""
    rec = entry(
        {
            "title": FAKE_TITLE,
            "author": "Smith, J. and Lee, K.",
            "year": "2022",
            "eprint": "2201.99999",
            "archiveprefix": "arXiv",
        },
        entry_type="misc",
    )
    run = Run(rec, WorkKind.PREPRINT)
    run.lookup("datacite", doi_id("10.48550/arxiv.2201.99999"), Outcome.NOT_FOUND, rule=datacite_rule)
    run.lookup("arxiv", arxiv_id("2201.99999"), Outcome.NOT_FOUND, rule=arxiv_rule)
    run.search("datacite", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert "id.not_registered" not in codes(res)
    assert res.verdict is not Verdict.LIKELY_FABRICATED


def test_row_10_disabled_by_configuration() -> None:
    """Rule A8: allow_likely_fabricated = false -> UNVERIFIED with every signal reported."""
    res = fabricated().decide(verdict=VerdictConfig(allow_likely_fabricated=False))
    assert res.verdict is Verdict.UNVERIFIED and row(res) == 11
    assert codes(res) == {"doi.not_registered", "search.no_candidate"}


def test_row_10_raised_thresholds_are_respected_and_recorded() -> None:
    res = fabricated().decide(verdict=VerdictConfig(min_strong_signal_groups=3))
    assert res.verdict is Verdict.UNVERIFIED
    assert res.thresholds.min_strong_signal_groups == 3


# -- row 11 ------------------------------------------------------------------------------------


def test_row_11_unverified_search_found_nothing() -> None:
    res = fabricated(doi=None).decide()
    assert res.verdict is Verdict.UNVERIFIED and row(res) == 11
    assert codes(res) == {"search.no_candidate"}


def test_row_11_unverified_with_abstaining_candidate() -> None:
    """Rule A2: a candidate with an unknown constraint blocks the accusation."""
    rec = fake_entry(FAKE_DOI)
    rec = entry(
        {f.name: f.value or "" for f in rec.fields.values()},
        field_uncertainty={
            "title": Uncertainty(confidence=Confidence.MEDIUM, reasons=("ligature_unmapped",))
        },
    )
    near = provider_record(
        "crossref",
        "10.5555/other",
        title="Graph priors for neural citation checking",
        authors="J. Smith; K. Lee",
        year=2022,
        doi="10.5555/other",
        container="Journal of Machine Learning Research",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra(FAKE_DOI, Outcome.NOT_FOUND)
    run.search("crossref", Outcome.FOUND, near)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.best_match is not None and res.best_match.decision is MatchDecision.ABSTAIN
    assert res.verdict is Verdict.UNVERIFIED and row(res) == 11
    # two strong groups were reported, but an abstaining candidate blocks the accusation
    assert {s.code for s in res.signals} >= {"doi.not_registered"}


# -- the cases that must never be LIKELY_FABRICATED -------------------------------------------


def test_never_fabricated_search_empty_alone() -> None:
    res = fabricated(doi=None).decide()
    assert res.verdict is Verdict.UNVERIFIED
    groups = {s.independence_group for s in res.signals}
    assert groups == {IndependenceGroup.SEARCH}


def test_never_fabricated_search_empty_with_second_unreachable_provider() -> None:
    res = fabricated(doi=None, openalex=Outcome.UNAVAILABLE, reason=UnavailableReason.RATE_LIMITED).decide()
    assert res.verdict is Verdict.UNRESOLVED
    assert "search.no_candidate" not in codes(res)


@pytest.mark.parametrize(
    ("kind", "entry_type"),
    [(WorkKind.BOOK, "book"), (WorkKind.THESIS, "phdthesis"), (WorkKind.SOFTWARE, "software")],
)
def test_never_fabricated_for_books_theses_software(kind: WorkKind, entry_type: str) -> None:
    rec = fake_entry(FAKE_DOI, kind_type=entry_type)
    run = Run(rec, kind)
    run.ra(FAKE_DOI, Outcome.NOT_FOUND)
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    run.search("datacite", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.verdict is Verdict.UNVERIFIED
    assert "search.no_candidate" not in codes(res)  # fewer than 2 relevant registries


def test_never_fabricated_medium_confidence_extracted_doi() -> None:
    rec = fake_entry(FAKE_DOI)
    rec = entry(
        {f.name: f.value or "" for f in rec.fields.values()},
        field_uncertainty={
            "doi": Uncertainty(confidence=Confidence.MEDIUM, reasons=("field_boundary_ambiguous",))
        },
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra(FAKE_DOI, Outcome.NOT_FOUND)
    run.search("crossref", Outcome.FOUND, *crossref_noise())  # type: ignore[arg-type]
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.verdict is Verdict.UNVERIFIED
    assert "doi.not_registered" not in codes(res)


def test_dehyphenated_doi_is_absent_only_if_every_reading_is() -> None:
    """Section 18.4: a PDF line break gives two readings; both must be absent."""
    rec = fake_entry("10.9999/does- notexist.xyz")
    rec = entry(
        {f.name: f.value or "" for f in rec.fields.values()},
        field_uncertainty={
            "doi": Uncertainty(confidence=Confidence.MEDIUM, reasons=("dehyphenation_ambiguous",))
        },
    )
    readings = ("10.9999/does-notexist.xyz", "10.9999/doesnotexist.xyz")
    both = Run(rec, WorkKind.JOURNAL_ARTICLE)
    for r in readings:
        both.ra(r, Outcome.NOT_FOUND)
    both.search("crossref", Outcome.FOUND, *crossref_noise())  # type: ignore[arg-type]
    both.search("openalex", Outcome.NOT_FOUND)
    res = both.decide()
    assert res.verdict is Verdict.LIKELY_FABRICATED
    sig = next(s for s in res.signals if s.code == "doi.not_registered")
    assert sig.readings_checked == tuple(sorted(readings))
    assert sig.basis_confidence is Confidence.HIGH

    one = Run(rec, WorkKind.JOURNAL_ARTICLE)
    one.ra(readings[0], Outcome.NOT_FOUND)
    one.ra(readings[1], Outcome.FOUND)
    one.search("crossref", Outcome.FOUND, *crossref_noise())  # type: ignore[arg-type]
    one.search("openalex", Outcome.NOT_FOUND)
    res = one.decide()
    assert "doi.not_registered" not in codes(res)
    assert res.verdict is not Verdict.LIKELY_FABRICATED

    partial = Run(rec, WorkKind.JOURNAL_ARTICLE)
    partial.ra(readings[0], Outcome.NOT_FOUND)  # the second reading was never checked
    partial.search("crossref", Outcome.NOT_FOUND)
    partial.search("openalex", Outcome.NOT_FOUND)
    assert partial.decide().verdict is Verdict.UNRESOLVED


def test_never_fabricated_crossref_404_for_a_datacite_doi() -> None:
    """Section 18.2: a Crossref 404 for a DataCite DOI is a routing fact, never absence."""
    doi = "10.48550/arxiv.2201.99999"
    rec = fake_entry(doi)
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra(doi, Outcome.FOUND, agency="DataCite")
    run.lookup("crossref", doi_id(doi), Outcome.NOT_FOUND)
    run.lookup("datacite", doi_id(doi), Outcome.NOT_FOUND)
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    # the registered DOI could not be read from its registry: unchecked, so row 9
    assert res.verdict is Verdict.UNRESOLVED
    assert "doi.not_registered" not in codes(res)
    assert any(t.step == "identifier.doi.registry_inconsistent" for t in res.trace)


@pytest.mark.parametrize(
    "reason",
    [UnavailableReason.RATE_LIMITED, UnavailableReason.SERVER_ERROR, UnavailableReason.TIMEOUT],
)
def test_never_fabricated_429_or_5xx_everywhere(reason: UnavailableReason) -> None:
    run = Run(fake_entry(FAKE_DOI), WorkKind.JOURNAL_ARTICLE)
    run.ra(FAKE_DOI, Outcome.UNAVAILABLE, reason=reason)
    for p in ("crossref", "openalex", "dblp"):
        run.search(p, Outcome.UNAVAILABLE, reason=reason)
    assert run.decide().verdict is Verdict.NOT_CHECKED

    answered_ra = Run(fake_entry(FAKE_DOI), WorkKind.JOURNAL_ARTICLE)
    answered_ra.ra(FAKE_DOI, Outcome.NOT_FOUND)
    for p in ("crossref", "openalex", "dblp"):
        answered_ra.search(p, Outcome.UNAVAILABLE, reason=reason)
    res = answered_ra.decide()
    assert res.verdict is Verdict.UNRESOLVED


def test_plugin_provider_needs_a_role() -> None:
    run = Run(fake_entry(), WorkKind.JOURNAL_ARTICLE)
    run.search("myplugin", Outcome.NOT_FOUND)
    with pytest.raises(ValueError, match="has no role"):
        run.decide()
    res = run.decide(roles={"myplugin": ProviderRole.SEARCH_REGISTRY})
    assert res.coverage[0].provider == "myplugin" and not res.coverage[0].relevant_to_work_kind
