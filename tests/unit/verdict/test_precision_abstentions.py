"""Regression tests for the precision rules of the verdict policy and the resolver: every case
is a minimised reference from the development corpus whose earlier verdict, link or correction
was wrong. The rule abstains (no link, no difference, no accusation) where the evidence does not
prove the statement."""

from __future__ import annotations

from dataclasses import replace

import pytest

from citeproof.core.matching.comparators import FamilyKeys, families_compatible
from citeproof.core.matching.constraints import locators_conflict, title_contained, title_numbers_differ
from citeproof.core.matching.resolver import AGREEMENT_RULE, VERSION_TIE_RULE, may_stop_search
from citeproof.core.verdict.policy import (
    LOCATORS_RULE,
    NUMBERS_RULE,
    RENDERED_RULE,
    ROW8_RULE,
    VERSION_UNKNOWN_RULE,
    venue_written_form,
    version_conflict,
)
from citeproof.model import (
    DiffOp,
    Identifier,
    IdentifierType,
    MatchDecision,
    Outcome,
    Relation,
    Verdict,
    VerificationResult,
    WorkKind,
)
from citeproof.model.enums import RecordSourceFormat
from tests.unit.matching.builders import rview
from tests.unit.verdict.builders import Run, doi_id, entry, provider_record, view

FRCNN_TITLE = "Faster R-CNN: Towards Real-Time Object Detection with Region Proposal Networks"
FRCNN_AUTHORS = "Shaoqing Ren; Kaiming He; Ross B. Girshick; Jian Sun"


def rules(res: VerificationResult) -> set[str]:
    return {t.rule for t in res.trace if t.rule}


# -- id.agreement@1 ----------------------------------------------------------------------------


def test_identifier_agreement_overrules_a_garbled_copy_of_the_same_doi() -> None:
    """Two registries answer the entry's DOI; one copy carries another title (a deposit error).
    The registry that agrees with the entry wins: no ID_POINTS_ELSEWHERE."""
    doi = "10.1016/j.jad.2019.01.009"
    rec = entry(
        {
            "author": "Raine, Adrian and Fung, Annis Lai Chu",
            "title": "Reactive and proactive aggression in adolescents and their parents",
            "journal": "Journal of Affective Disorders",
            "year": "2019",
            "doi": doi,
        }
    )
    good = provider_record(
        "crossref",
        doi,
        title="Reactive and proactive aggression in adolescents and their parents",
        authors="Adrian Raine; Annis Lai Chu Fung",
        year=2019,
        doi=doi,
        container="Journal of Affective Disorders",
    )
    garbled = provider_record(
        "openalex",
        "W1",
        title="Corrigendum to a study of soil bacteria in arctic lakes",
        authors="Q. Zhang",
        year=2011,
        doi=doi,
        container="Journal of Affective Disorders",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra(doi, Outcome.FOUND)
    run.lookup("crossref", doi_id(doi), Outcome.FOUND, good)
    run.lookup("openalex", doi_id(doi), Outcome.FOUND, garbled)
    res = run.decide()
    assert res.verdict is not Verdict.ID_POINTS_ELSEWHERE
    assert res.verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert AGREEMENT_RULE in rules(res)


def test_a_lone_record_of_another_work_still_points_elsewhere() -> None:
    doi = "10.1016/j.jad.2019.01.009"
    rec = entry(
        {
            "author": "Raine, Adrian and Fung, Annis Lai Chu",
            "title": "Reactive and proactive aggression in adolescents and their parents",
            "journal": "Journal of Affective Disorders",
            "year": "2019",
            "doi": doi,
        }
    )
    other = provider_record(
        "crossref",
        doi,
        title="Corrigendum to a study of soil bacteria in arctic lakes",
        authors="Q. Zhang",
        year=2011,
        doi=doi,
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra(doi, Outcome.FOUND)
    run.lookup("crossref", doi_id(doi), Outcome.FOUND, other)
    res = run.decide()
    assert res.verdict is Verdict.ID_POINTS_ELSEWHERE
    assert AGREEMENT_RULE not in rules(res)


# -- title.contained@1 -------------------------------------------------------------------------


def test_a_title_that_absorbed_the_author_list_is_not_another_work() -> None:
    """moshkov: the reference put the authors in front of the title. Without
    ``title.contained@1`` the DOI's record (title score below the floor) is not taken for the
    cited work and the entry stays UNRESOLVED; with it, the record is the cited work and the
    malformed title is stated as a title difference."""
    doi = "10.1007/978-3-540-69029-0_18"
    rec = entry(
        {
            "author": "Moshkov, Mikhail Ju. and Piliszczuk, Marcin and Zielosko, Beata",
            "title": "Moshkov, M. J., Piliszczuk, M., Zielosko, B. On partial covers, reducts and decision rules",
            "year": "2009",
            "doi": doi,
        },
        entry_type="incollection",
    )
    rec_ = provider_record(
        "crossref",
        doi,
        title="On Partial Covers, Reducts and Decision Rules",
        authors="Mikhail Ju. Moshkov; Marcin Piliszczuk; Beata Zielosko",
        year=2008,
        kind=WorkKind.BOOK_CHAPTER,
        doi=doi,
    )
    assert title_contained(view(rec, WorkKind.BOOK_CHAPTER), rview(rec_))
    run = Run(rec, WorkKind.BOOK_CHAPTER)
    run.ra(doi, Outcome.FOUND)
    run.lookup("crossref", doi_id(doi), Outcome.FOUND, rec_)
    res = run.decide()
    assert res.verdict is not Verdict.ID_POINTS_ELSEWHERE
    assert "id.resolves_to_other_work" not in {s.code for s in res.signals}
    assert res.best_match is not None and res.best_match.candidate_id == f"crossref:{doi}"
    assert res.verdict is Verdict.METADATA_MISMATCH
    assert ("title", DiffOp.CHANGE) in {(d.field, d.op) for d in res.field_differences}
    assert all(d.field != "doi" for d in res.field_differences)


def test_title_containment_needs_four_tokens() -> None:
    rec = entry({"title": "Book reviews of current work", "author": "Doe, J.", "year": "2000"})
    short = provider_record("crossref", "10.1000/x", title="Book reviews", doi="10.1000/x")
    assert not title_contained(view(rec, WorkKind.JOURNAL_ARTICLE), rview(short))


# -- corporate authors -------------------------------------------------------------------------


def test_corporate_name_followed_by_garbled_acronym_is_compatible() -> None:
    body = "deutsche gesellschaft fur psychiatrie und psychotherapie"
    assert families_compatible(FamilyKeys((body,)), FamilyKeys((body + " punesdd",)))
    assert not families_compatible(FamilyKeys(("smith",)), FamilyKeys(("smithson",)))


# -- verdict.identifier_record@1 ---------------------------------------------------------------


def test_identifier_record_with_another_title_is_no_metadata_mismatch() -> None:
    """An invented title with real authors and a real DOI of their other paper: the identifier
    record is not shown to be the cited work, so no field of it is proposed."""
    doi = "10.1093/bioinformatics/btq033"
    rec = entry(
        {
            "author": "Groner, Matthew and Sullivan, Kevin",
            "title": "Adaptive graph priors for streaming protein interaction networks",
            "journal": "Bioinformatics",
            "year": "2010",
            "doi": doi,
        }
    )
    real = provider_record(
        "crossref",
        doi,
        title="Sequence alignment benchmarks for low coverage genomes",
        authors="Matthew Groner; Kevin Sullivan",
        year=2010,
        doi=doi,
        container="Bioinformatics",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra(doi, Outcome.FOUND)
    run.lookup("crossref", doi_id(doi), Outcome.FOUND, real)
    run.search("crossref", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.verdict not in (Verdict.METADATA_MISMATCH, Verdict.VERIFIED_WITH_CORRECTIONS, Verdict.VERIFIED)
    assert res.field_differences == ()
    assert ROW8_RULE in rules(res)


# -- resolve.version_tie@1 ---------------------------------------------------------------------


def test_entry_without_version_and_two_matching_versions_is_ambiguous() -> None:
    rec = entry(
        {
            "title": FRCNN_TITLE,
            "author": "Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian",
            "year": "2016",
        },
        entry_type="misc",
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
        volume="39",
        issue="6",
        pages="1137-1149",
    )
    # Crossref links the article to its preprint (a has-preprint relation)
    tpami = tpami.model_copy(
        update={
            "relations": (
                Relation(
                    type="has-preprint",
                    target=Identifier(type=IdentifierType.ARXIV, value="1506.01497"),
                    evidence=tpami.evidence,
                ),
            )
        }
    )
    corr = provider_record(
        "arxiv",
        "1506.01497",
        title=FRCNN_TITLE,
        authors=FRCNN_AUTHORS,
        year=2015,
        years=(2015, 2016),  # first and last arXiv version
        kind=WorkKind.PREPRINT,
        arxiv="1506.01497",
        doi="10.48550/arxiv.1506.01497",
    )
    run = Run(rec, WorkKind.OTHER)
    run.search("crossref", Outcome.FOUND, tpami)
    run.search("arxiv", Outcome.FOUND, corr)
    res = run.decide()
    assert res.verdict is Verdict.AMBIGUOUS
    assert res.field_differences == ()
    assert VERSION_TIE_RULE in rules(res)
    resolution = run.resolution()
    assert [r.candidate_id for r in resolution.version_tied] == ["crossref:10.1109/tpami.2016.2577031"]
    # a version tie alone does not hold the search open: the early stop depends only on the
    # best candidate's support, as without the tie (more registries cannot say which is cited)
    untied = replace(resolution, ambiguous=False, version_tied=())
    assert may_stop_search(resolution) == may_stop_search(untied)


# -- verdict.version_conflict@1 ----------------------------------------------------------------


def test_preprint_identifier_with_a_published_venue_proposes_nothing() -> None:
    """pyrgelis: the entry names a journal and gives the arXiv DOI; which version is cited is
    not known, so no field of the preprint record is proposed."""
    doi = "10.48550/arxiv.1708.06145"
    rec = entry(
        {
            "author": "Pyrgelis, Apostolos and Troncoso, Carmela and De Cristofaro, Emiliano",
            "title": "Knock knock, who's there? Membership inference on aggregate location data",
            "journal": "Network and Distributed System Security Symposium",
            "year": "2018",
            "doi": doi,
        }
    )
    pre = provider_record(
        "datacite",
        doi,
        title="Knock Knock, Who's There? Membership Inference on Aggregate Location Data",
        authors="Apostolos Pyrgelis; Carmela Troncoso; Emiliano De Cristofaro",
        year=2017,
        kind=WorkKind.PREPRINT,
        doi=doi,
        arxiv="1708.06145",
        container="arXiv",
    )
    assert version_conflict(rec, pre) is not None
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra(doi, Outcome.FOUND, agency="DataCite")
    run.lookup("datacite", doi_id(doi), Outcome.FOUND, pre)
    res = run.decide()
    assert res.verdict is Verdict.METADATA_MISMATCH
    assert res.field_differences == ()


# -- verdict.rendered_text@1 -------------------------------------------------------------------


def _rendered(fields: dict[str, str], raw: str, entry_type: str = "misc") -> object:
    return entry(
        fields,
        entry_type=entry_type,
        source_format=RecordSourceFormat.BBL_BIBITEM,
        raw_text=raw,
    )


def _wakefield_record() -> object:
    return provider_record(
        "crossref",
        "10.1016/s0140-6736(97)11096-0",
        title="Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children",
        authors="AJ Wakefield; SH Murch; A Anthony",
        year=1998,
        doi="10.1016/s0140-6736(97)11096-0",
        container="The Lancet",
        volume="351",
        issue="9103",
        pages="637-641",
    )


def test_rendered_entry_type_and_printed_values_are_not_defects() -> None:
    """A bibitem has no written entry type, and a value the typeset text prints verbatim was
    only missed by the extractor: neither is reported as a difference."""
    title = "Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children"
    raw = (
        "\\bibitem[Wakefield et~al.(1998)]{wakefield} A.~J. Wakefield, S.~H. Murch, and A.~Anthony. "
        f"{title}. \\newblock \\emph{{The Lancet}}, 351(9103):637--641, 1998."
    )
    rec = _rendered(
        {
            "author": "Wakefield, A. J. and Murch, S. H. and Anthony, A.",
            "title": title,
            "volume": "351",
            "number": "9103",
            "pages": "637--641",
            "year": "1998",
        },
        raw,
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)  # type: ignore[arg-type]
    run.search("crossref", Outcome.FOUND, _wakefield_record())
    res = run.decide()
    assert res.verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert not any(d.field == "@type" for d in res.field_differences)
    assert not any(d.field == "journal" and d.op is DiffOp.CHANGE for d in res.field_differences)
    assert RENDERED_RULE in rules(res)


def test_rendered_author_order_swap_stays_a_defect() -> None:
    """karan (A-SWAP): the printed list has the first two authors swapped; the bibitem label
    names them in the right order but is not part of the reference text."""
    title = "Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children"
    raw = (
        "\\bibitem[Wakefield et~al.(1998)]{wakefield} S.~H. Murch, A.~J. Wakefield, and A.~Anthony. "
        f"{title}. \\newblock \\emph{{The Lancet}}, 351(9103):637--641, 1998."
    )
    rec = _rendered(
        {
            "author": "Murch, S. H. and Wakefield, A. J. and Anthony, A.",
            "title": title,
            "journal": "The Lancet",
            "volume": "351",
            "number": "9103",
            "pages": "637--641",
            "year": "1998",
        },
        raw,
        entry_type="article",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)  # type: ignore[arg-type]
    run.search("crossref", Outcome.FOUND, _wakefield_record())
    res = run.decide()
    assert any(d.field == "author" for d in res.field_differences)


# -- DBLP short venue names --------------------------------------------------------------------


def test_dblp_short_venue_is_never_proposed() -> None:
    """kwon: DBLP calls the venue "NeurIPS"; the entry's full name is not a wrong venue."""
    rec = entry(
        {
            "author": "Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian",
            "title": FRCNN_TITLE,
            "booktitle": "Advances in Neural Information Processing Systems 28",
            "pages": "91--99",
            "year": "2015",
        },
        entry_type="inproceedings",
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
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.search("dblp", Outcome.FOUND, nips)
    res = run.decide()
    assert not any(d.field == "booktitle" for d in res.field_differences)
    assert res.verdict is not Verdict.METADATA_MISMATCH


# -- title.numbers@1 ---------------------------------------------------------------------------


def test_another_number_of_a_series_is_not_linked() -> None:
    """petty: bulletin no. 658 is cited; the registry offers no. 659 of the same series."""
    rec = entry(
        {
            "author": "Petty, Joan",
            "title": "NIST time and frequency bulletin, no. 658",
            "year": "2012",
        },
        entry_type="techreport",
    )
    sibling = provider_record(
        "crossref",
        "10.6028/nist.ir.7890",
        title="NIST time and frequency bulletin, no. 659",
        authors="Joan Petty",
        year=2012,
        kind=WorkKind.REPORT,
        doi="10.6028/nist.ir.7890",
    )
    run = Run(rec, WorkKind.REPORT)
    run.search("crossref", Outcome.FOUND, sibling)
    res = run.decide()
    assert res.verdict not in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS, Verdict.METADATA_MISMATCH)
    assert res.best_match is None and res.field_differences == ()
    assert NUMBERS_RULE in rules(res)


def test_title_numbers_compare_digit_runs() -> None:
    a = entry({"title": "Entanglement in SU(4) spin chains", "author": "Doe, J.", "year": "2001"})
    b = provider_record("crossref", "10.1000/su", title="Entanglement in SU4 spin chains", doi="10.1000/su")
    assert not title_numbers_differ(view(a, WorkKind.JOURNAL_ARTICLE), rview(b))


# -- locator.conflict@1 ------------------------------------------------------------------------


def _salton(volume: str, number: str, pages: str) -> Run:
    rec = entry(
        {
            "author": "Salton, Gerard",
            "title": "Abstracts chosen from current issues of journals in the retrieval area",
            "journal": "SIGIR Forum",
            "volume": volume,
            "number": number,
            "pages": pages,
            "year": "1982",
        }
    )
    other_issue = provider_record(
        "crossref",
        "10.1145/1095450.1095452",
        title="Abstracts: chosen from current issues of journals in the retrieval area",
        authors="Gerard Salton",
        year=1982,
        doi="10.1145/1095450.1095452",
        container="ACM SIGIR Forum",
        volume="16",
        issue="4",
        pages="10-16",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, other_issue)
    return run


def test_recurring_item_from_another_issue_is_not_linked() -> None:
    res = _salton("17", "1", "23--34").decide()
    assert res.verdict not in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS, Verdict.METADATA_MISMATCH)
    assert res.best_match is None and res.field_differences == ()
    assert LOCATORS_RULE in rules(res)


def test_overlapping_pages_stay_a_correctable_difference() -> None:
    """wen (P-FIRST): the first page is wrong but the ranges overlap; the issue differs too.
    The record is the cited article with two wrong locators."""
    run = _salton("16", "5", "12--16")
    assert not locators_conflict(
        view(run.record, WorkKind.JOURNAL_ARTICLE), rview(run.candidates[0].provider_record)
    )
    res = run.decide()
    assert res.best_match is not None and res.best_match.decision is MatchDecision.MATCH
    assert LOCATORS_RULE not in rules(res)


# -- venue.written_form@2 ----------------------------------------------------------------------


def test_venue_written_forms() -> None:
    assert venue_written_form("{Fundam. Informaticae}", "Fundamenta Informaticae")
    assert venue_written_form(
        "Euro surveillance : bulletin Europeen sur les maladies transmissibles = European "
        "communicable disease bulletin",
        "Eurosurveillance",
    )
    assert not venue_written_form("Nature Communications", "Nature")
    assert not venue_written_form("Fundam", "Fundamenta Informaticae")
    assert not venue_written_form("Physical Review B", "Physical Review Letters")


# -- verdict.version_unknown@1 -----------------------------------------------------------------


def _ganguly(title: str) -> VerificationResult:
    rec = entry({"author": "Ganguly, D.", "title": title, "year": "2014"}, entry_type="misc")
    published = provider_record(
        "crossref",
        "10.1515/anona-2014-0005",
        title="Sign changing solutions of the Hardy-Sobolev-Maz'ya equation",
        authors="Debdip Ganguly",
        year=2014,
        doi="10.1515/anona-2014-0005",
        container="Advances in Nonlinear Analysis",
    )
    run = Run(rec, WorkKind.OTHER)
    run.search("crossref", Outcome.FOUND, published)
    return run.decide()


def test_misc_entry_differing_from_the_published_record_is_not_accused() -> None:
    """ganguly: the @misc entry cites the arXiv preprint, whose title is singular."""
    res = _ganguly("Sign changing solution of the hardy-sobolev-maz'ya equation")
    assert res.verdict is not Verdict.METADATA_MISMATCH
    assert res.field_differences == () and res.best_match is None
    assert VERSION_UNKNOWN_RULE in rules(res)


def test_misc_entry_equal_to_the_published_record_is_still_linked() -> None:
    res = _ganguly("Sign changing solutions of the Hardy-Sobolev-Maz'ya equation")
    assert res.verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert VERSION_UNKNOWN_RULE not in rules(res)


# -- character entities in a title -------------------------------------------------------------


def test_html_entity_in_the_title_is_a_correctable_difference() -> None:
    """zhao: the entry title carries "\\&amp;" copied from an HTML page; the registry title has
    "&". The reference names the right work: the title is corrected, not a mismatch."""
    doi = "10.48550/arxiv.2310.03534"
    title = "3D-Aware Hypothesis & Verification for Generalizable Relative Object Pose Estimation"
    rec = entry(
        {
            "author": "Zhao, Chen and Zhang, Tong and Salzmann, Mathieu",
            "title": title.replace("&", "\\&amp;"),
            "year": "2023",
            "doi": doi,
        },
        entry_type="misc",
    )
    pre = provider_record(
        "datacite",
        doi,
        title=title,
        authors="Chen Zhao; Tong Zhang; Mathieu Salzmann",
        year=2023,
        kind=WorkKind.PREPRINT,
        doi=doi,
        arxiv="2310.03534",
    )
    run = Run(rec, WorkKind.PREPRINT)
    run.ra(doi, Outcome.FOUND, agency="DataCite")
    run.lookup("datacite", doi_id(doi), Outcome.FOUND, pre)
    res = run.decide()
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    (diff,) = [d for d in res.field_differences if d.field == "title"]
    assert diff.after == title


# -- resolve.version_tie@3: both versions in one work cluster ----------------------------------

SIHAG_TITLE = "Explainable Brain Age Prediction using coVariance Neural Networks"
SIHAG_AUTHORS = "Saurabh Sihag; Gonzalo Mateos; Corey McMillan; Alejandro Ribeiro"


def _sihag_records() -> tuple[object, object, object]:
    """The NeurIPS paper (Crossref), its arXiv preprint (DataCite) and the OpenAlex work that
    carries both identifiers, so that all three fall into one work cluster."""
    published = provider_record(
        "crossref",
        "10.52202/075280-2034",
        title=SIHAG_TITLE,
        authors=SIHAG_AUTHORS,
        year=2023,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        doi="10.52202/075280-2034",
        container="Advances in Neural Information Processing Systems 36",
        pages="46958-46988",
    )
    preprint = provider_record(
        "datacite",
        "10.48550/arxiv.2305.18370",
        title=SIHAG_TITLE,
        authors=SIHAG_AUTHORS,
        year=2023,
        kind=WorkKind.PREPRINT,
        doi="10.48550/arxiv.2305.18370",
        arxiv="2305.18370",
    )
    merged = provider_record(
        "openalex",
        "W7133206473",
        title=SIHAG_TITLE,
        authors=SIHAG_AUTHORS,
        year=2023,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        doi="10.52202/075280-2034",
        arxiv="2305.18370",
        container="Neural Information Processing Systems",
    )
    return published, preprint, merged


def test_both_versions_in_one_cluster_tie_for_an_entry_without_version() -> None:
    """sihag (bbl track): the typeset reference prints authors, title and year only. Before, the
    NeurIPS record was linked and its DOI and booktitle were proposed, although the reference
    may cite the arXiv preprint of the same year. Both versions are in one work cluster (an
    aggregator record carries both identifiers), so the tie is reported as AMBIGUOUS and nothing
    is proposed."""
    rec = entry(
        {
            "author": "Sihag, S. and Mateos, G. and McMillan, C. and Ribeiro, A.",
            "title": "Explainable brain age prediction using covariance neural networks",
            "year": "2023",
        },
        entry_type="misc",
    )
    published, preprint, merged = _sihag_records()
    run = Run(rec, WorkKind.OTHER)
    run.search("crossref", Outcome.FOUND, published)
    run.search("datacite", Outcome.FOUND, preprint)
    run.search("openalex", Outcome.FOUND, merged)
    resolution = run.resolution()
    assert len({a.result.work_cluster_id for a in resolution.assessments}) == 1
    assert resolution.version_tied
    res = run.decide()
    assert res.verdict is Verdict.AMBIGUOUS
    assert res.field_differences == ()
    assert VERSION_TIE_RULE in rules(res)


def test_entry_naming_its_version_has_no_version_tie() -> None:
    """The same records for an entry that names the NeurIPS proceedings: the entry says which
    version it cites, so there is no tie."""
    rec = entry(
        {
            "author": "Sihag, Saurabh and Mateos, Gonzalo and McMillan, Corey and Ribeiro, Alejandro",
            "title": SIHAG_TITLE,
            "booktitle": "Advances in Neural Information Processing Systems",
            "year": "2023",
        },
        entry_type="inproceedings",
    )
    published, preprint, merged = _sihag_records()
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.search("crossref", Outcome.FOUND, published)
    run.search("datacite", Outcome.FOUND, preprint)
    run.search("openalex", Outcome.FOUND, merged)
    assert not run.resolution().version_tied
    res = run.decide()
    assert res.verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert VERSION_TIE_RULE not in rules(res)


# -- verdict.same_version_values@1 -------------------------------------------------------------

DAI_TITLE = "An Empowerment-based Solution to Robotic Manipulation Tasks with Sparse Rewards"
DAI_AUTHORS = "Siyu Dai; Wei Xu; Andreas Hofmann; Brian Williams"


def test_values_come_only_from_the_version_that_was_matched() -> None:
    """dai (bbl track): a 2020 reference without venue matches the 2020 arXiv preprint. The
    Robotics: Science and Systems 2021 paper is in the same work cluster (an aggregator record
    holds both identifiers) but matches less well (year 2021). Before, its DOI and booktitle
    were proposed for the reference to the preprint; now only the preprint's own DOI is."""
    rec = entry(
        {
            "author": "Dai, S. and Xu, W. and Hofmann, A. and Williams, B.",
            "title": "An empowerment-based solution to robotic manipulation tasks with sparse rewards",
            "year": "2020",
        },
        entry_type="misc",
    )
    preprint = provider_record(
        "datacite",
        "10.48550/arxiv.2010.07986",
        title=DAI_TITLE,
        authors=DAI_AUTHORS,
        year=2020,
        years=(2020, 2021),
        kind=WorkKind.PREPRINT,
        doi="10.48550/arxiv.2010.07986",
        arxiv="2010.07986",
    )
    published = provider_record(
        "crossref",
        "10.15607/rss.2021.xvii.001",
        title=DAI_TITLE,
        authors=DAI_AUTHORS,
        year=2021,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        doi="10.15607/rss.2021.xvii.001",
        container="Robotics: Science and Systems XVII",
    )
    merged = provider_record(
        "openalex",
        "W3173212615",
        title=DAI_TITLE,
        authors=DAI_AUTHORS,
        year=2021,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        doi="10.15607/rss.2021.xvii.001",
        arxiv="2010.07986",
        container="Robotics: Science and Systems",
    )
    run = Run(rec, WorkKind.OTHER)
    run.search("datacite", Outcome.FOUND, preprint)
    run.search("crossref", Outcome.FOUND, published)
    run.search("openalex", Outcome.FOUND, merged)
    res = run.decide()
    assert res.best_match is not None and res.best_match.candidate_id == "datacite:10.48550/arxiv.2010.07986"
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    assert {(d.field, d.op, d.after) for d in res.field_differences} == {
        ("doi", DiffOp.ADD, "10.48550/arxiv.2010.07986")
    }


# -- verdict.venue_unconfirmed@1 ---------------------------------------------------------------

KWON_TITLE = "Preference Distillation via Value based Reinforcement Learning"


def test_a_venue_that_no_record_of_the_work_has_is_not_confirmed() -> None:
    """kwon (an H-TA/VI hybrid, bbl track): title and authors of a NeurIPS 2025 paper with the
    booktitle and pages of an ICWS 2024 paper. DBLP's record matched; its venue "NeurIPS" is a
    short name that is never proposed, so the reference was VERIFIED_WITH_CORRECTIONS with only
    a year change. The printed venue shares nothing with the venue of any record of the work,
    so the reference is not confirmed: no link and no correction."""
    rec = entry(
        {
            "author": "Kwon, M. and Ko, J. and Kim, K. and Kim, J.",
            "title": "Preference distillation via value based reinforcement learning",
            "booktitle": "2024 IEEE International Conference on Web Services (ICWS)",
            "pages": "535--544",
            "year": "2024",
        },
        entry_type="inproceedings",
    )
    dblp = provider_record(
        "dblp",
        "conf/nips/KwonKKK25",
        title=KWON_TITLE + ".",
        authors="Minchan Kwon; Junwon Ko; Kangil Kim; Junmo Kim",
        year=2025,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        dblp="conf/nips/KwonKKK25",
        container="NeurIPS",
    )
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.search("dblp", Outcome.FOUND, dblp)
    res = run.decide()
    assert res.verdict not in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert res.field_differences == ()
    assert res.best_match is None
    assert "verdict.venue_unconfirmed@1" in rules(res)


def test_a_venue_written_differently_is_still_confirmed() -> None:
    """The same DBLP record for a reference that prints the full NeurIPS name: the names share
    a word, so the reference is linked as before."""
    rec = entry(
        {
            "author": "Kwon, Minchan and Ko, Junwon and Kim, Kangil and Kim, Junmo",
            "title": KWON_TITLE,
            "booktitle": "Advances in Neural Information Processing Systems",
            "year": "2025",
        },
        entry_type="inproceedings",
    )
    dblp = provider_record(
        "dblp",
        "conf/nips/KwonKKK25",
        title=KWON_TITLE + ".",
        authors="Minchan Kwon; Junwon Ko; Kangil Kim; Junmo Kim",
        year=2025,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        dblp="conf/nips/KwonKKK25",
        container="Advances in Neural Information Processing Systems 38",
    )
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.search("dblp", Outcome.FOUND, dblp)
    res = run.decide()
    assert res.verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert "verdict.venue_unconfirmed@1" not in rules(res)


# -- signal.reading_confirmed@1 ----------------------------------------------------------------


def test_a_cut_reading_of_a_confirmed_doi_points_nowhere() -> None:
    """R-dev-007, PDF typeset with plainnat, ``alhawari2011xby5``: the DOI
    ``10.4018/ijcee.2011040104`` breaks at the line end, so extraction also offers the reading
    ``10.4018/ijcee`` (the journal's own DOI). The full reading is confirmed by Crossref; the cut
    reading resolving to the journal record is no evidence that the reference names another
    work, so the reference is not ``ID_POINTS_ELSEWHERE``."""
    from citeproof.model.enums import Confidence
    from citeproof.model.fields import Alternative, Uncertainty

    doi, cut = "10.4018/ijcee.2011040104", "10.4018/ijcee"
    title = "Ethical decision making with information systems students: An exploratory study"
    fields = {
        "author": "Alhawari, Samer and Talet, Amine Nehari",
        "title": title,
        "journal": "International Journal of Cyber Ethics in Education",
        "year": "2011",
        "doi": doi,
    }
    unc = Uncertainty(
        confidence=Confidence.MEDIUM,
        alternatives=(Alternative(reading=cut),),
        reasons=("doi_reading_alternatives",),
    )
    rec = entry(fields, field_uncertainty={"doi": unc})
    article = provider_record(
        "crossref",
        doi,
        title=title,
        authors="Samer Alhawari; Amine Nehari Talet",
        year=2011,
        doi=doi,
        container="International Journal of Cyber Ethics in Education",
    )
    journal = provider_record(
        "crossref",
        cut,
        title="International Journal of Cyber Ethics in Education",
        year=2022,
        doi=cut,
        kind=WorkKind.OTHER,
        flags=("fragment_or_container",),
    )
    journal_oa = provider_record(
        "openalex",
        "W4213264944",
        title="International Journal of Cyber Ethics in Education",
        authors="Wei Hsu",
        year=2022,
        doi=cut,
        kind=WorkKind.OTHER,
        container="International Journal of Cyber Ethics in Education",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra(doi, Outcome.FOUND, agency="Crossref")
    run.ra(cut, Outcome.FOUND, agency="Crossref")
    run.lookup("crossref", doi_id(doi), Outcome.FOUND, article)
    run.lookup("crossref", doi_id(cut), Outcome.FOUND, journal)
    run.lookup("openalex", doi_id(cut), Outcome.FOUND, journal_oa)
    res = run.decide()
    assert res.verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert not any(s.code == "id.resolves_to_other_work" for s in res.signals)
    # an entry whose DOI has no alternative reading is unaffected
    plain = Run(entry(fields), WorkKind.JOURNAL_ARTICLE)
    plain.ra(doi, Outcome.FOUND, agency="Crossref")
    plain.lookup("crossref", doi_id(doi), Outcome.FOUND, article)
    assert plain.decide().verdict is Verdict.VERIFIED


# -- title.slip@1 --------------------------------------------------------------------------------


def _slip(entry_title: str, *, with_doi: bool) -> VerificationResult:
    doi = "10.9999/brothers.1982.0001"
    fields = {
        "author": "Aschheim, Steven E.",
        "title": entry_title,
        "year": "1982",
        "journal": "Jewish Studies",
    }
    if with_doi:
        fields["doi"] = doi
    rec = entry(fields)
    published = provider_record(
        "crossref",
        doi,
        title="Brothers and strangers: the East European Jew in German and German-Jewish consciousness",
        authors="Steven E. Aschheim",
        year=1982,
        doi=doi,
        container="Jewish Studies",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    if with_doi:
        run.ra(doi, Outcome.FOUND, agency="Crossref")
        run.lookup("crossref", doi_id(doi), Outcome.FOUND, published)
    else:
        run.search("crossref", Outcome.FOUND, published)
    return run.decide()


@pytest.mark.parametrize("with_doi", [True, False], ids=["by-doi", "by-venue"])
def test_a_title_one_letter_off_the_record_is_a_correctable_slip(with_doi: bool) -> None:
    """A typing slip on either side ("Germany" for the record's "German") with every author,
    the year and the DOI or the venue agreeing is no identity difference (``title.slip@1``)."""
    res = _slip(
        "Brothers and strangers: the East European Jew in Germany and German-Jewish consciousness",
        with_doi=with_doi,
    )
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS, res.verdict


def test_a_title_several_words_off_the_record_stays_a_mismatch() -> None:
    res = _slip("Brothers and strangers: the Jews of Germany and their consciousness", with_doi=True)
    assert res.verdict is Verdict.METADATA_MISMATCH, res.verdict
