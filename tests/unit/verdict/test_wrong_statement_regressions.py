"""Regression tests for verdicts and corrections on correct references that were accused or
corrected wrongly: a collaboration cited by its name, a reprint DOI carried by an aggregator,
and an article number with a leading zero. Each case is minimised from a real reference."""

from __future__ import annotations

import pytest

from citeproof.core.matching.comparators import UNCERTAIN, FamilyKeys, WorkView, compare_authors
from citeproof.core.normalize.names import authors_comparable, corporate_only, parse_name_list
from citeproof.model import Outcome, Verdict, VerificationResult, WorkKind
from citeproof.model.person import Person
from citeproof.model.provider import Relation
from tests.unit.verdict.builders import Run, arxiv_id, doi_id, entry, provider_record

LIGO_DOI = "10.1103/PhysRevLett.116.061102"

#: The first names of the registry's list of 1012 authors, then the collaborations it also names.
LIGO_MEMBERS = (
    "B. P. Abbott; R. Abbott; T. D. Abbott; M. R. Abernathy; F. Acernese; K. Ackley; C. Adams; "
    "T. Adams; P. Addesso; R. X. Adhikari; V. B. Adya; C. Affeldt; M. Agathos; K. Agatsuma"
)


def _persons(raw: str) -> tuple[Person, ...]:
    return parse_name_list(raw).persons


def _ligo(record_authors: str | tuple[Person, ...]) -> VerificationResult:
    """ligo2016: the collaboration cited by its name, every other field correct."""
    rec = entry(
        {
            "author": "{LIGO Scientific Collaboration and Virgo Collaboration}",
            "title": "Observation of Gravitational Waves from a Binary Black Hole Merger",
            "journal": "Physical Review Letters",
            "volume": "116",
            "number": "6",
            "pages": "061102",
            "year": "2016",
            "doi": LIGO_DOI,
        }
    )
    crossref = provider_record(
        "crossref",
        LIGO_DOI.casefold(),
        title="Observation of Gravitational Waves from a Binary Black Hole Merger",
        authors=record_authors,
        year=2016,
        doi=LIGO_DOI.casefold(),
        container="Physical Review Letters",
        volume="116",
        issue="6",
        article_number="061102",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.lookup("crossref", doi_id(LIGO_DOI.casefold()), Outcome.FOUND, crossref)
    return run.decide()


def test_a_collaboration_cited_by_its_name_is_not_a_mismatch() -> None:
    """Before: METADATA_MISMATCH, one CP-META-003 per member and a correction replacing the
    collaboration by 1012 names; the authors comparison was ``some_overlap`` (weight -1000)."""
    members = (*_persons(LIGO_MEMBERS.replace("; ", " and ")), *_persons("{LIGO Scientific Collaboration}"))
    res = _ligo(members)
    assert res.verdict is Verdict.VERIFIED
    assert all(d.field != "author" for d in res.field_differences)
    assert res.best_match is not None
    authors = next(c for c in res.best_match.comparisons if c.field == "authors")
    assert authors.level == UNCERTAIN and authors.weight == 0


def test_an_article_number_with_a_leading_zero_is_the_same_number() -> None:
    """Before: pages ``diff`` (-1737) for "061102" against the article number "061102"."""
    res = _ligo(LIGO_MEMBERS)
    assert res.best_match is not None
    pages = next(c for c in res.best_match.comparisons if c.field == "pages")
    assert pages.level == "same"


def test_corporate_against_persons_is_not_comparable() -> None:
    group = _persons("{LIGO Scientific Collaboration and Virgo Collaboration}")
    people = _persons("Abbott, B. P. and Abbott, R.")
    assert corporate_only(group) and not corporate_only(people)
    assert not authors_comparable(group, people) and not authors_comparable(people, group)
    assert authors_comparable(group, group) and authors_comparable(people, people)
    # a list of people that also names the group is still not a list of the group alone
    assert not authors_comparable(group, (*people, *group))
    a = WorkView(work_kind=WorkKind.JOURNAL_ARTICLE, authors=group, author_families=(FamilyKeys(("x",)),))
    b = WorkView(
        work_kind=WorkKind.JOURNAL_ARTICLE,
        authors=people,
        author_families=(FamilyKeys(("abbott",)), FamilyKeys(("abbott",))),
    )
    assert compare_authors(a, b)[0] == UNCERTAIN


# -- resolve.aggregator_doi_version@1 ------------------------------------------------------------

REPRINT_DOI = "10.1016/b978-1-4832-1446-7.50035-2"
PDP_TITLE = "Learning Internal Representations by Error Propagation"


def _rumelhart(*, with_registry_record: bool) -> VerificationResult:
    """rumelhart1986: the chapter in Parallel Distributed Processing (1986, pp. 318-362). Semantic
    Scholar's record has the 1986 year but the DOI of the 1988 reprint in "Readings in Cognitive
    Science" (pp. 399-421), and pages of neither."""
    rec = entry(
        {
            "author": "Rumelhart, David E. and Hinton, Geoffrey E. and Williams, Ronald J.",
            "title": PDP_TITLE,
            "booktitle": "Parallel Distributed Processing: Explorations in the Microstructure of Cognition",
            "publisher": "MIT Press",
            "pages": "318--362",
            "year": "1986",
        },
        entry_type="incollection",
    )
    s2 = provider_record(
        "semanticscholar",
        "319f22bd5abfd67ac15988aa5c7f705f018c3ccd",
        title=PDP_TITLE,
        authors="D. Rumelhart; Geoffrey E. Hinton; Ronald J. Williams",
        year=1986,
        doi=REPRINT_DOI,
        kind=WorkKind.OTHER,
        pages="673-695",
    )
    run = Run(rec, WorkKind.BOOK_CHAPTER)
    if with_registry_record:
        reprint = provider_record(
            "crossref",
            REPRINT_DOI,
            title=PDP_TITLE,
            authors="D.E. Rumelhart; G.E. Hinton; R.J. Williams",
            year=1988,
            doi=REPRINT_DOI,
            kind=WorkKind.BOOK_CHAPTER,
            container="Readings in Cognitive Science",
            pages="399-421",
        )
        run.search("crossref", Outcome.FOUND, reprint)
    else:
        run.search("crossref", Outcome.NOT_FOUND)
    run.search("semanticscholar", Outcome.FOUND, s2)
    return run.decide()


def test_an_aggregators_doi_of_another_version_is_not_the_link() -> None:
    """Before: VERIFIED to the reprint DOI, a CP-META-007 suggestion to add it and a page claim
    "semanticscholar has 673-695"; the registry record of that DOI (1988, pp. 399-421) was a
    NON_MATCH among the alternatives."""
    res = _rumelhart(with_registry_record=True)
    assert res.verdict not in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert all(d.field not in ("doi", "pages") for d in res.field_differences)
    s2 = next(
        a
        for a in (res.best_match, *res.alternatives)
        if a is not None and a.candidate_id.startswith("semantic")
    )
    capped = {c.constraint_id: c.result.value for c in s2.constraints}
    assert capped["resolve.aggregator_doi_version@1"] == "false"
    assert s2.decision.value == "possible"


def test_without_the_registry_record_the_aggregator_is_not_capped() -> None:
    """Control: nothing shows that the DOI belongs to another version."""
    res = _rumelhart(with_registry_record=False)
    assert res.best_match is not None and res.best_match.candidate_id.startswith("semanticscholar")
    assert all(c.constraint_id != "resolve.aggregator_doi_version@1" for c in res.best_match.constraints)


def test_a_technical_report_is_another_version_of_a_chapter() -> None:
    """The ICS 8506 report (1985, DTIC DOI) was linked to the 1986 chapter, with corrections of
    the year and the publisher taken from the report."""
    rec = entry(
        {
            "author": "Rumelhart, David E. and Hinton, Geoffrey E. and Williams, Ronald J.",
            "title": PDP_TITLE,
            "booktitle": "Parallel Distributed Processing",
            "publisher": "MIT Press",
            "year": "1986",
        },
        entry_type="incollection",
    )
    report = provider_record(
        "crossref",
        "10.21236/ada164453",
        title=PDP_TITLE,
        authors="David E. Rumelhart; Geoffrey E. Hinton; Ronald J. Williams",
        year=1985,
        doi="10.21236/ada164453",
        kind=WorkKind.REPORT,
        publisher="Defense Technical Information Center",
    )
    run = Run(rec, WorkKind.BOOK_CHAPTER)
    run.search("crossref", Outcome.FOUND, report)
    res = run.decide()
    assert res.verdict not in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert res.field_differences == ()
    # the same report cited as a report is linked
    tr = entry(
        {
            "author": "Rumelhart, David E. and Hinton, Geoffrey E. and Williams, Ronald J.",
            "title": PDP_TITLE,
            "institution": "Institute for Cognitive Science, University of California, San Diego",
            "number": "ICS 8506",
            "year": "1985",
        },
        entry_type="techreport",
    )
    run = Run(tr, WorkKind.REPORT)
    run.search("crossref", Outcome.FOUND, report)
    assert run.decide().verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)


# -- resolve.aggregator_identifier@1, verdict.book_author_order@1 ---------------------------------

ESL = "The Elements of Statistical Learning: Data Mining, Inference, and Prediction"


def _hastie(*, dblp_order: str) -> VerificationResult:
    """hastie2001: the first edition (2001). DBLP has the first edition with the DOI
    10.1007/978-0-387-21606-5 and the second edition (2009) with 10.1007/978-0-387-84858-7;
    Semantic Scholar's record has the year 2001, the first edition's DBLP key and the second
    edition's DOI."""
    rec = entry(
        {
            "author": "Hastie, Trevor and Tibshirani, Robert and Friedman, Jerome",
            "title": ESL,
            "publisher": "Springer",
            "edition": "1",
            "year": "2001",
        },
        entry_type="book",
    )
    first = provider_record(
        "dblp",
        "books/sp/HastieFT01",
        title=ESL,
        authors=dblp_order,
        year=2001,
        doi="10.1007/978-0-387-21606-5",
        dblp="books/sp/HastieFT01",
        kind=WorkKind.BOOK,
    )
    second = provider_record(
        "dblp",
        "books/lib/HastieTF09",
        title=ESL,
        authors="Trevor Hastie; Robert Tibshirani; Jerome H. Friedman",
        year=2009,
        doi="10.1007/978-0-387-84858-7",
        dblp="books/lib/HastieTF09",
        kind=WorkKind.BOOK,
    )
    s2 = provider_record(
        "semanticscholar",
        "4cd4ccd9225f0a3c79cd4c72bd171039e28f2ab6",
        title=ESL,
        authors="T. Hastie; R. Tibshirani; J. Friedman",
        year=2001,
        doi="10.1007/978-0-387-84858-7",
        dblp="books/sp/HastieFT01",
        kind=WorkKind.BOOK,
    )
    run = Run(rec, WorkKind.BOOK)
    run.search("dblp", Outcome.FOUND, first, second)
    run.search("semanticscholar", Outcome.FOUND, s2)
    return run.decide()


def test_two_editions_are_never_one_work_cluster() -> None:
    """Before: the first edition was matched, but its work cluster (and the reported matched
    work) was the second edition, dblp:books/lib/HastieTF09, joined through Semantic Scholar."""
    res = _hastie(dblp_order="Trevor Hastie; Jerome H. Friedman; Robert Tibshirani")
    assert res.best_match is not None
    assert res.best_match.work_cluster_id != "dblp:books/lib/HastieTF09"
    second = next(a for a in res.alternatives if a.candidate_id == "dblp:books/lib/HastieTF09")
    assert second.work_cluster_id != res.best_match.work_cluster_id
    assert all(d.after != "10.1007/978-0-387-84858-7" for d in res.field_differences)


def test_an_author_order_of_one_source_is_no_book_mismatch() -> None:
    """Before: METADATA_MISMATCH and an author-order correction from DBLP alone."""
    res = _hastie(dblp_order="Trevor Hastie; Jerome H. Friedman; Robert Tibshirani")
    assert res.verdict is not Verdict.METADATA_MISMATCH
    assert all(d.field != "author" for d in res.field_differences)


def test_two_sources_agreeing_on_another_order_still_correct_a_book() -> None:
    """Control: DBLP and Crossref both give the other order, and no source gives the entry's."""
    rec = entry(
        {
            "author": "Hastie, Trevor and Tibshirani, Robert and Friedman, Jerome",
            "title": ESL,
            "year": "2001",
        },
        entry_type="book",
    )
    order = "Trevor Hastie; Jerome H. Friedman; Robert Tibshirani"
    doi = "10.1007/978-0-387-21606-5"
    dblp = provider_record(
        "dblp", "books/sp/HastieFT01", title=ESL, authors=order, year=2001, doi=doi, kind=WorkKind.BOOK
    )
    crossref = provider_record(
        "crossref", doi, title=ESL, authors=order, year=2001, doi=doi, kind=WorkKind.BOOK
    )
    run = Run(rec, WorkKind.BOOK)
    run.search("dblp", Outcome.FOUND, dblp)
    run.search("crossref", Outcome.FOUND, crossref)
    res = run.decide()
    assert any(d.field == "author" for d in res.field_differences)


# -- verdict.merged_versions@1 ---------------------------------------------------------------------


def _choi(*, dblp_arxiv: str | None = None, with_dblp: bool = True) -> VerificationResult:
    """choi2024vly5 (dev): an ICML 2024 paper whose only match was an OpenAlex work merged from
    the arXiv preprint and the conference paper. The adapter keeps the preprint's id only as a
    ``location`` relation, so the work has no identifier of its own; DBLP's proceedings record
    names the arXiv id only when its ``ee`` points to arXiv (``dblp_arxiv``)."""
    title = "Embodied CoT Distillation From LLM To Edge Robots"
    rec = entry(
        {
            "author": "Choi, Wonje and Kim, Woo Kyung and Woo, Honguk",
            "title": title,
            "booktitle": "Proceedings of the 41st International Conference on Machine Learning (ICML)",
            "year": "2024",
        },
        entry_type="inproceedings",
    )
    oa = provider_record(
        "openalex",
        "W4399447811",
        title=title,
        authors="Wonje Choi; Woo Kyung Kim; Honguk Woo",
        year=2024,
        kind=WorkKind.OTHER,
        flags=("openalex.preprint_doi_moved",),
    )
    location = Relation(type="location", target=arxiv_id("2406.03057"), evidence=oa.evidence)
    oa = oa.model_copy(update={"relations": (location,)})
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.FOUND, oa)
    if with_dblp:
        dblp = provider_record(
            "dblp",
            "conf/icml/ChoiKW24",
            title=title,
            authors="Wonje Choi; Woo Kyung Kim; Honguk Woo",
            year=2024,
            kind=WorkKind.PROCEEDINGS_ARTICLE,
            dblp="conf/icml/ChoiKW24",
            arxiv=dblp_arxiv,
            container="ICML",
        )
        run.search("dblp", Outcome.FOUND, dblp)
    return run.decide()


def test_a_merged_aggregator_work_alone_is_not_certified() -> None:
    """Before: VERIFIED with the OpenAlex work as the only link."""
    res = _choi(with_dblp=False)
    assert res.verdict not in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert "verdict.merged_versions@1" in {t.rule for t in res.trace}


@pytest.mark.parametrize("dblp_arxiv", [None, "2406.03057"], ids=["dblp_without_arxiv", "dblp_with_arxiv"])
def test_a_registry_record_of_the_same_version_confirms_the_merged_work(dblp_arxiv: str | None) -> None:
    """Without the arXiv id the DBLP record shares no identifier with the merged work; it is
    its published half (``resolve.merged_work_version@1``), not a competitor (AMBIGUOUS)."""
    res = _choi(dblp_arxiv=dblp_arxiv)
    assert res.verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert res.best_match is not None and res.best_match.candidate_id == "dblp:conf/icml/ChoiKW24"
    assert "verdict.merged_versions@1" not in {t.rule for t in res.trace}
