"""Signal emission rules, identifier checks and coverage rows (VERIFICATION_PROTOCOL.md sections
2, 4, 5, 9.6)."""

from __future__ import annotations

import pytest

from citeproof.config.models import MatchingConfig
from citeproof.core.verdict.signals import (
    HYBRID_STOPWORDS,
    RaReading,
    build_coverage,
    check_identifiers,
    entry_identifiers,
    non_stopword_tokens,
    required_reachable,
    strong_groups,
)
from citeproof.model import (
    Confidence,
    IdentifierType,
    Outcome,
    ProviderRole,
    UnavailableReason,
    WorkKind,
)
from citeproof.model.enums import IndependenceGroup, SignalStrength
from citeproof.model.fields import Alternative, Uncertainty
from citeproof.model.verdict import SIGNAL_CATALOGUE, Signal
from tests.support.factories import make_evidence_ref
from tests.unit.verdict.builders import Run, dblp_id, doi_id, entry, provider_record, relevance, view
from tests.unit.verdict.test_decision_rows import FAKE_DOI, crossref_noise, fake_entry

# -- entry identifiers -----------------------------------------------------------------------


def test_entry_identifiers_two_dois_arxiv_dblp_pmid() -> None:
    rec = entry(
        {
            "title": "T",
            "doi": "10.1000/abc",
            "url": "https://doi.org/10.1000/xyz",
            "eprint": "2101.00001",
            "archiveprefix": "arXiv",
            "dblp": "conf/x/Doe21",
            "pmid": "12345",
        }
    )
    ids = entry_identifiers(rec, view(rec, WorkKind.JOURNAL_ARTICLE))
    assert [(i.type, i.readings, i.field) for i in ids] == [
        (IdentifierType.DOI, ("10.1000/abc",), "doi"),
        (IdentifierType.DOI, ("10.1000/xyz",), "url"),
        (IdentifierType.ARXIV, ("2101.00001",), "eprint"),
        (IdentifierType.DBLP, ("conf/x/Doe21",), "dblp"),
        (IdentifierType.PMID, ("12345",), "pmid"),
    ]
    assert all(i.confidence is Confidence.EXACT for i in ids)


def test_arxiv_doi_is_checked_once_as_a_doi() -> None:
    rec = entry(
        {"title": "T", "doi": "10.48550/arXiv.1706.03762", "eprint": "1706.03762", "archiveprefix": "arXiv"},
        entry_type="misc",
    )
    ids = entry_identifiers(rec, view(rec, WorkKind.PREPRINT))
    assert [i.key for i in ids] == ["arxiv:1706.03762"]
    assert ids[0].type is IdentifierType.DOI


def test_reading_uncertainty_is_raised_to_high_but_truncation_lowers_it() -> None:
    dehyph = entry(
        {"title": "T", "doi": "10.9999/does- notexist.xyz"},
        field_uncertainty={
            "doi": Uncertainty(confidence=Confidence.LOW, reasons=("dehyphenation_ambiguous",))
        },
    )
    (ident,) = entry_identifiers(dehyph, view(dehyph, WorkKind.JOURNAL_ARTICLE))
    assert ident.readings == ("10.9999/does-notexist.xyz", "10.9999/doesnotexist.xyz")
    assert ident.confidence is Confidence.HIGH

    other_reason = entry(
        {"title": "T", "doi": "10.9999/x"},
        field_uncertainty={"doi": Uncertainty(confidence=Confidence.MEDIUM, reasons=("ligature_unmapped",))},
    )
    (ident,) = entry_identifiers(other_reason, view(other_reason, WorkKind.JOURNAL_ARTICLE))
    assert ident.confidence is Confidence.MEDIUM

    many = entry(
        {"title": "T", "doi": "10.9999/a0"},
        field_uncertainty={
            "doi": Uncertainty(
                confidence=Confidence.MEDIUM,
                reasons=("doi_reading_alternatives",),
                alternatives=tuple(Alternative(reading=f"10.9999/a{i}") for i in range(1, 6)),
            )
        },
    )
    (ident,) = entry_identifiers(many, view(many, WorkKind.JOURNAL_ARTICLE))
    assert len(ident.readings) == 4  # MAX_IDENTIFIER_READINGS
    assert ident.confidence is Confidence.MEDIUM  # beyond the cap: never strong


# -- identifier checks -----------------------------------------------------------------------


def _checks(run: Run) -> tuple[object, ...]:
    ids = entry_identifiers(run.record, view(run.record, run.kind))
    return check_identifiers(ids, tuple(run.lookups), run.evidence, tuple(run.ra_answers))


def test_doi_without_any_ra_answer_is_unchecked() -> None:
    run = Run(fake_entry(FAKE_DOI), WorkKind.JOURNAL_ARTICLE)
    (chk,) = _checks(run)
    assert not chk.checked and "no lookup" in chk.unchecked_reason  # type: ignore[attr-defined]


def test_doi_absent_needs_the_documented_rule() -> None:
    run = Run(fake_entry(FAKE_DOI), WorkKind.JOURNAL_ARTICLE).ra(FAKE_DOI, Outcome.NOT_FOUND)
    (chk,) = _checks(run)
    assert chk.checked and chk.absent  # type: ignore[attr-defined]
    ids = entry_identifiers(run.record, view(run.record, run.kind))
    # the evidence behind the answer is unknown: absence is not documented
    (chk,) = check_identifiers(ids, (), {}, tuple(run.ra_answers))
    assert chk.checked and not chk.absent


def test_registered_doi_with_unavailable_registry_is_unchecked() -> None:
    doi = "10.1109/cvpr.2016.90"
    run = Run(fake_entry(doi), WorkKind.JOURNAL_ARTICLE).ra(doi, Outcome.FOUND)
    run.lookup("crossref", doi_id(doi), Outcome.UNAVAILABLE, reason=UnavailableReason.TIMEOUT)
    (chk,) = _checks(run)
    assert not chk.checked and "timeout" in chk.unchecked_reason  # type: ignore[attr-defined]


def test_registered_doi_at_agency_without_registry_is_unchecked_unless_a_record_came_back() -> None:
    """mEDRA, JaLC, KISTI, ... have no 1.0 registry: a registered DOI that the OpenAlex
    singleton does not return could not be read, so it is not checked (row 9)."""
    doi = "10.1400/12345"
    run = Run(fake_entry(doi), WorkKind.JOURNAL_ARTICLE).ra(doi, Outcome.FOUND, agency="mEDRA")
    run.lookup("openalex", doi_id(doi), Outcome.NOT_FOUND)
    (chk,) = _checks(run)
    assert not chk.checked and not chk.absent  # type: ignore[attr-defined]
    assert chk.unchecked_reason == "registry 10.1400/12345 (mEDRA): no record"  # type: ignore[attr-defined]
    found = Run(fake_entry(doi), WorkKind.JOURNAL_ARTICLE).ra(doi, Outcome.FOUND, agency="mEDRA")
    found.lookup(
        "openalex", doi_id(doi), Outcome.FOUND, provider_record("openalex", "W1", title="T", doi=doi)
    )
    (chk,) = _checks(found)
    assert chk.checked and not chk.absent  # type: ignore[attr-defined]
    timeout = Run(fake_entry(doi), WorkKind.JOURNAL_ARTICLE).ra(doi, Outcome.FOUND, agency="mEDRA")
    timeout.lookup("openalex", doi_id(doi), Outcome.UNAVAILABLE, reason=UnavailableReason.TIMEOUT)
    (chk,) = _checks(timeout)
    assert not chk.checked and "timeout" in chk.unchecked_reason  # type: ignore[attr-defined]


def test_dblp_key_documented_absent() -> None:
    rec = entry({"title": "T", "author": "Doe, J.", "dblp": "conf/x/Doe21"}, entry_type="inproceedings")
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE).lookup("dblp", dblp_id("conf/x/Doe21"), Outcome.NOT_FOUND)
    (chk,) = _checks(run)
    assert chk.checked and chk.absent  # type: ignore[attr-defined]
    anti_bot = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    anti_bot.lookup("dblp", dblp_id("conf/x/Doe21"), Outcome.UNAVAILABLE, reason=UnavailableReason.ANTI_BOT)
    (chk,) = _checks(anti_bot)
    assert not chk.checked  # type: ignore[attr-defined]


def test_pmid_without_pubmed_is_unchecked() -> None:
    rec = entry({"title": "T", "pmid": "9500320"})
    (chk,) = _checks(Run(rec, WorkKind.JOURNAL_ARTICLE))
    assert not chk.checked  # type: ignore[attr-defined]


def test_arxiv_needs_both_registries() -> None:
    rec = entry({"title": "T", "eprint": "2201.99999", "archiveprefix": "arXiv"}, entry_type="misc")
    only_dc = Run(rec, WorkKind.PREPRINT).lookup(
        "datacite", doi_id("10.48550/arxiv.2201.99999"), Outcome.NOT_FOUND
    )
    (chk,) = _checks(only_dc)
    assert not chk.checked and "arxiv" in chk.unchecked_reason  # type: ignore[attr-defined]
    found = Run(rec, WorkKind.PREPRINT).lookup(
        "datacite",
        doi_id("10.48550/arxiv.2201.99999"),
        Outcome.FOUND,
        provider_record("datacite", "10.48550/arxiv.2201.99999", title="T", doi="10.48550/arxiv.2201.99999"),
    )
    (chk,) = _checks(found)
    assert chk.checked and not chk.absent  # type: ignore[attr-defined]


# -- coverage --------------------------------------------------------------------------------


def test_coverage_rows_aggregate_calls_in_plan_order() -> None:
    run = Run(fake_entry(FAKE_DOI), WorkKind.JOURNAL_ARTICLE)
    run.ra(FAKE_DOI, Outcome.NOT_FOUND)
    run.lookup(
        "crossref", doi_id("10.1000/a"), Outcome.FOUND, provider_record("crossref", "10.1000/a", title="T")
    )
    run.search("crossref", Outcome.UNAVAILABLE, reason=UnavailableReason.RUN_BUDGET_EXHAUSTED)
    run.search("crossref", Outcome.UNAVAILABLE, reason=UnavailableReason.RATE_LIMITED)
    run.search("openalex", Outcome.NOT_FOUND)
    run.search("dblp", Outcome.FOUND, provider_record("dblp", "conf/x/Y", title="T", dblp="conf/x/Y"))
    run.lookup(
        "retraction_watch", doi_id("10.1000/a"), Outcome.UNAVAILABLE, reason=UnavailableReason.DISABLED
    )
    rows = {
        r.provider: r
        for r in build_coverage(
            tuple(run.lookups), WorkKind.JOURNAL_ARTICLE, relevance(), ra=tuple(run.ra_answers)
        )
    }
    assert list(rows) == ["crossref", "dblp", "doi_ra", "openalex", "retraction_watch"]
    cr = rows["crossref"]
    # the first unavailable call sent nothing; the reason comes from the first call that did
    assert (cr.outcome, cr.unavailable_reason, cr.requests) == (
        Outcome.UNAVAILABLE,
        UnavailableReason.RATE_LIMITED,
        2,
    )
    assert cr.relevant_to_work_kind
    assert (rows["dblp"].outcome, rows["dblp"].relevant_to_work_kind) == (Outcome.FOUND, False)
    assert (rows["doi_ra"].role, rows["doi_ra"].outcome) == (
        ProviderRole.REGISTRATION_AGENCY,
        Outcome.NOT_FOUND,
    )
    assert (rows["openalex"].outcome, rows["openalex"].requests) == (Outcome.NOT_FOUND, 1)
    rw = rows["retraction_watch"]
    assert (rw.role, rw.requests, rw.unavailable_reason) == (
        ProviderRole.DATASET,
        0,
        UnavailableReason.DISABLED,
    )


def test_coverage_answered_then_refused_without_request() -> None:
    run = Run(fake_entry(), WorkKind.JOURNAL_ARTICLE)
    run.lookup(
        "crossref", doi_id("10.1000/a"), Outcome.FOUND, provider_record("crossref", "10.1000/a", title="T")
    )
    run.search("crossref", Outcome.UNAVAILABLE, reason=UnavailableReason.PRIVACY_BLOCKED)
    (row,) = build_coverage(tuple(run.lookups), WorkKind.JOURNAL_ARTICLE, relevance())
    assert (row.outcome, row.unavailable_reason, row.requests) == (
        Outcome.UNAVAILABLE,
        UnavailableReason.PRIVACY_BLOCKED,
        0,
    )


def test_doi_ra_row_found_when_any_reading_has_an_agency() -> None:
    ev = "a" * 64
    rows = build_coverage(
        (),
        WorkKind.JOURNAL_ARTICLE,
        relevance(),
        ra=(
            RaReading("10.1/a", Outcome.FOUND, agency="Crossref", evidence_id=ev),
            RaReading("10.1/b", Outcome.UNAVAILABLE, unavailable_reason=UnavailableReason.TIMEOUT),
        ),
    )
    assert rows[0].outcome is Outcome.FOUND and rows[0].requests == 2
    with pytest.raises(ValueError, match="cite evidence"):
        RaReading("10.1/a", Outcome.NOT_FOUND)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [(WorkKind.JOURNAL_ARTICLE, 2), (WorkKind.PREPRINT, 2), (WorkKind.BOOK, 1), (WorkKind.THESIS, 0)],
)
def test_required_reachable(kind: WorkKind, expected: int) -> None:
    assert required_reachable(kind, relevance(), 2) == expected


# -- search.no_candidate ---------------------------------------------------------------------


def test_no_candidate_blocked_by_a_non_match_at_lower() -> None:
    """Section 18.1: the 2025 re-deposits are NON_MATCH but still block ``search.no_candidate``."""
    rec = entry(
        {"title": "Attention is All you Need", "author": "Vaswani, Ashish and Shazeer, Noam", "year": "2017"},
        entry_type="inproceedings",
    )
    redeposit = provider_record(
        "crossref",
        "10.65215/pc26a033",
        title="Attention Is All You Need",
        authors="Ashish Vaswani; Noam Shazeer",
        year=2025,
        kind=WorkKind.PREPRINT,
        doi="10.65215/pc26a033",
    )
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.search("crossref", Outcome.FOUND, redeposit)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.best_match is not None and res.best_match.total_weight >= 4000
    assert "search.no_candidate" not in {s.code for s in res.signals}


def test_no_candidate_needs_a_high_title() -> None:
    rec = fake_entry()
    rec = entry(
        {f.name: f.value or "" for f in rec.fields.values()},
        field_uncertainty={
            "title": Uncertainty(confidence=Confidence.MEDIUM, reasons=("ligature_unmapped",))
        },
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    assert run.decide().signals == ()


def test_no_candidate_cites_every_reachable_search() -> None:
    run = Run(fake_entry(), WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, *crossref_noise())  # type: ignore[arg-type]
    run.search("openalex", Outcome.NOT_FOUND)
    run.search("dblp", Outcome.NOT_FOUND)
    (sig,) = run.decide().signals
    assert sig.code == "search.no_candidate"
    assert {e.provider for e in sig.evidence} == {"crossref", "openalex"}  # dblp is not relevant
    assert sig.detail == "reachable=crossref,openalex lower=4000"


# -- hybrid ----------------------------------------------------------------------------------


def test_stopwords_and_token_count() -> None:
    assert non_stopword_tokens("deep residual learning for image recognition") == (
        "deep",
        "residual",
        "learning",
        "image",
        "recognition",
    )
    assert {"for", "the", "of", "a"} <= HYBRID_STOPWORDS


def test_h2_not_for_short_generic_titles() -> None:
    rec = entry({"title": "Deep learning", "author": "Doe, Jane and Roe, Rick", "year": "2015"})
    other = provider_record(
        "crossref", "10.1038/nature14539", title="Deep learning", authors="Yann LeCun; Yoshua Bengio", year=2015,
        doi="10.1038/nature14539",
    )  # fmt: skip
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, other)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert not any(s.code.startswith("hybrid.") for s in res.signals)


def test_h2_needs_complete_author_lists() -> None:
    title = "Graph neural network priors for citation verification tasks"
    rec = entry({"title": title, "author": "Doe, Jane and others", "year": "2021"})
    other = provider_record(
        "crossref",
        "10.5555/g",
        title=title,
        authors="Max Mustermann; Erika Musterfrau",
        year=2021,
        doi="10.5555/g",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, other)
    run.search("openalex", Outcome.NOT_FOUND)
    assert not any(s.code.startswith("hybrid.") for s in run.decide().signals)
    complete = entry({"title": title, "author": "Doe, Jane and Roe, Richard", "year": "2021"})
    run2 = Run(complete, WorkKind.JOURNAL_ARTICLE)
    run2.search("crossref", Outcome.FOUND, other)
    run2.search("openalex", Outcome.NOT_FOUND)
    sig = next(s for s in run2.decide().signals if s.code == "hybrid.authors_disjoint_on_exact_title")
    assert sig.detail == "X=crossref:10.5555/g" and sig.basis_fields == ("author", "title")


def test_h2_needs_two_authors_in_the_entry() -> None:
    """khan (bbl track, a single-author reference whose author was replaced): the record of the
    exact title names another author. With one listed author a wrong or misspelled name is as
    likely as a second work, so no hybrid is suspected (``HYBRID_MIN_AUTHORS``)."""
    title = (
        "Children's strategies for coping with adverse home environments: An interpretation "
        "using attachment theory"
    )
    rec = entry({"title": title, "author": "Khan, U.", "journal": "Child Abuse & Neglect", "year": "1992"})
    record = provider_record(
        "crossref",
        "10.1016/0145-2134(92)90043-q",
        title=title,
        authors="Patricia M. Crittenden",
        year=1992,
        doi="10.1016/0145-2134(92)90043-q",
        container="Child Abuse & Neglect",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, record)
    run.search("openalex", Outcome.NOT_FOUND)
    assert not any(s.code.startswith("hybrid.") for s in run.decide().signals)


def test_h2_ignores_records_that_are_not_articles() -> None:
    """A record of the exact title that is a book, a review or a data set by other people is
    another kind of work with the same name, not the second half of a merged reference."""
    title = "Graph neural network priors for citation verification tasks"
    rec = entry({"title": title, "author": "Doe, Jane and Roe, Richard", "year": "2021"})
    review = provider_record(
        "crossref", "10.5555/g", title=title, authors="Max Mustermann; Erika Musterfrau", year=2021,
        doi="10.5555/g", kind=WorkKind.OTHER,
    )  # fmt: skip
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, review)
    run.search("openalex", Outcome.NOT_FOUND)
    assert not any(s.code.startswith("hybrid.") for s in run.decide().signals)


def _handbook_run(kind: WorkKind) -> Run:
    """cassidy: "Handbook of Attachment" (3rd ed.) by Cassidy and Shaver. One record is the same
    book with its subtitle (authors and venue agree, title differs); another record has the
    exact short title by other people. H1 would read that as two works merged."""
    rec = entry(
        {
            "title": "Handbook of Attachment",
            "author": "Cassidy, J and Shaver, PR",
            "publisher": "Guilford",
            "year": "2016",
        },
        entry_type="book" if kind is WorkKind.BOOK else "article",
    )
    same_book = provider_record(
        "openalex",
        "W2945938142",
        title="Handbook of attachment: theory, research, and clinical applications",
        authors="Jude Cassidy; Phillip R. Shaver",
        year=2016,
        kind=WorkKind.BOOK,
    )
    other = provider_record(
        "openalex",
        "W1425578583",
        title="Handbook of Attachment",
        authors="Ross A. Thompson; Kathryn Lagattuta",
        year=2008,
        kind=WorkKind.BOOK,
    )
    run = Run(rec, kind)
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.FOUND, same_book, other)
    return run


def test_hybrid_predicates_apply_to_articles_only() -> None:
    """``hybrid.scope@1``: books share titles with other editions, reviews and series volumes by
    other people, so no hybrid is suspected for a book (cassidy, bowlby, churchward)."""
    assert not any(s.code.startswith("hybrid.") for s in _handbook_run(WorkKind.BOOK).decide().signals)


def test_h1_needs_an_identity_group_on_both_sides() -> None:
    """aad (a reference whose author was replaced): the DOI record agrees on title and DOI and
    names another author; a second record of the same book agrees only on the venue. H1 read
    that as two works merged. ``hybrid.sides@1``: a venue (or year) that agrees with another
    record is a coincidence; each side must supply title, authors or identifier, and the
    authors must be part of the split. (The real entry is a chapter; the kind is set to a
    proceedings article here so that ``hybrid.scope@1`` does not already decide it.)"""
    doi = "10.1142/9789814390163_0001"
    rec = entry(
        {
            "title": "The Five Instructions (TASI 2011)",
            "author": "Aad, G.",
            "booktitle": "The Dark Secrets of the Terascale",
            "pages": "1--37",
            "year": "2013",
            "doi": doi,
        },
        entry_type="inproceedings",
    )
    chapter = provider_record(
        "openalex", "W1495365374", title="The Five Instructions (TASI 2011)", authors="P. Ramond", year=2013,
        doi=doi, kind=WorkKind.PROCEEDINGS_ARTICLE, container="World Scientific eBooks", pages="1-37",
    )  # fmt: skip
    book = provider_record(
        "crossref", "10.1142/8388", title="The Dark Secrets of the Terascale: Proceedings of TASI 2011",
        authors="Tilman Plehn; Tao Han", year=2013, doi="10.1142/8388", kind=WorkKind.PROCEEDINGS_ARTICLE,
        container="The Dark Secrets of the Terascale",
    )  # fmt: skip
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.ra(doi, Outcome.FOUND, agency="Crossref")
    run.lookup("openalex", doi_id(doi), Outcome.FOUND, chapter)
    run.search("crossref", Outcome.FOUND, book)
    assert not any(s.code == "hybrid.fields_from_two_works" for s in run.decide().signals)


# -- id.resolves_to_other_work ---------------------------------------------------------------


def test_resolves_elsewhere_signal_cites_the_identifier_record() -> None:
    from tests.unit.verdict.test_decision_rows import _vaswani_entry, resnet

    run = Run(_vaswani_entry("10.1109/CVPR.2016.90"), WorkKind.PROCEEDINGS_ARTICLE)
    run.ra("10.1109/cvpr.2016.90", Outcome.FOUND)
    run.lookup("crossref", doi_id("10.1109/cvpr.2016.90"), Outcome.FOUND, resnet())  # type: ignore[arg-type]
    res = run.decide()
    sig = next(s for s in res.signals if s.code == "id.resolves_to_other_work")
    assert sig.independence_group is IndependenceGroup.ID_RESOLUTION
    assert sig.basis_fields == ("author", "title")
    assert sig.detail.startswith("crossref:10.1109/cvpr.2016.90 title_score=")
    assert sig.evidence[0].provider == "crossref"


# -- internal --------------------------------------------------------------------------------


def test_year_after_as_of_date_is_weak() -> None:
    run = Run(fake_entry(year="2031"), WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.NOT_FOUND)
    res = run.decide()
    sig = next(s for s in res.signals if s.code == "internal.year_after_as_of_date")
    assert sig.strength is SignalStrength.WEAK and sig.detail == "year=2031 as_of_year=2026"
    assert "internal.year_after_as_of_date" not in {
        s.code
        for s in Run(fake_entry(year="2026"), WorkKind.JOURNAL_ARTICLE)
        .search("crossref", Outcome.NOT_FOUND)
        .decide()
        .signals
    }


@pytest.mark.parametrize(
    ("pages", "kind", "fires"),
    [
        ("200--100", WorkKind.BOOK, True),
        ("1--900", WorkKind.JOURNAL_ARTICLE, True),
        ("1--900", WorkKind.BOOK, False),
        ("1--34", WorkKind.JOURNAL_ARTICLE, False),
    ],
)
def test_page_range_implausible(pages: str, kind: WorkKind, fires: bool) -> None:
    run = Run(fake_entry(pages=pages), kind)
    run.search("crossref", Outcome.NOT_FOUND)
    codes = {s.code for s in run.decide().signals}
    assert ("internal.page_range_implausible" in codes) is fires


def test_doi_prefix_venue_mismatch() -> None:
    rec = fake_entry("10.9999/fake.1", journal="The Lancet", year="1998")
    lancet = provider_record(
        "crossref",
        "10.1016/s0140-6736(97)11096-0",
        title="Ileal-lymphoid-nodular hyperplasia",
        year=1998,
        doi="10.1016/s0140-6736(97)11096-0",
        container="The Lancet",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra("10.9999/fake.1", Outcome.NOT_FOUND)
    run.search("crossref", Outcome.FOUND, lancet)
    run.search("openalex", Outcome.NOT_FOUND)
    sig = next(s for s in run.decide().signals if s.code == "internal.doi_prefix_venue_mismatch")
    assert sig.strength is SignalStrength.WEAK
    assert sig.detail == "prefix=10.9999 venue_prefixes=10.1016"
    assert sig.basis_fields == ("doi", "journal")


def test_signal_groups_come_from_the_catalogue() -> None:
    ref = make_evidence_ref()
    sigs = [
        Signal(
            code=code,
            strength=SignalStrength.WEAK,
            independence_group=spec.group,
            basis_confidence=Confidence.HIGH,
            evidence=(ref,),
            readings_checked=("x",),
        )
        for code, spec in SIGNAL_CATALOGUE.items()
    ]
    assert strong_groups(sigs) == ()
    strong = Signal(
        code="search.no_candidate",
        strength=SignalStrength.STRONG,
        independence_group=IndependenceGroup.SEARCH,
        basis_confidence=Confidence.EXACT,
        evidence=(ref,),
    )
    assert strong_groups([*sigs, strong]) == (IndependenceGroup.SEARCH,)


def test_matching_config_changes_the_cut() -> None:
    """``search.no_candidate`` uses the configured ``lower`` threshold."""
    run = Run(fake_entry(), WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, *crossref_noise())  # type: ignore[arg-type]
    run.search("openalex", Outcome.NOT_FOUND)
    cfg = MatchingConfig(lower=-20000, upper=12000)
    res = run.decide(matching=cfg)
    assert "search.no_candidate" not in {s.code for s in res.signals}
